"""The flashed Sienna EPS's limit on the openpilot side: Galaxy's row (starview/eps_limit.py) and the lateral
controller's steer_max hook (selfdrive/controls/lib/latcontrol.py). The car side: opendbc's test_starview_eps.py."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota import starview_eps
from opendbc.car.toyota.values import CAR
from openpilot.starpilot.system.starview import eps_limit

OPENPILOT = Path(__file__).resolve().parents[4]


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
  monkeypatch.setattr(starview_eps, "SETTING", str(tmp_path / "eps_limit"))
  monkeypatch.setattr(starview_eps, "FAULT_NOTE", str(tmp_path / "eps_limit_fault.json"))
  return tmp_path


class Owner:
  def __init__(self, car=CAR.TOYOTA_SIENNA_4TH_GEN, *, parked=True, key=True):
    cp = interfaces[car].get_non_essential_params(car)
    cp.secOcKeyAvailable = key
    self.cp = cp.as_reader()
    self.parked = parked

  def vehicle_params(self):
    return self.cp

  def vehicle_fingerprint(self):
    return str(self.cp.carFingerprint)

  def authority(self, group):
    return group == "preferences" or (group == "parked_preferences" and self.parked)


def request(owner, row, value, **changes):
  fields = {"key": eps_limit.KEY, "value": value, "expected": row.source,
            "vehicle_fingerprint": owner.vehicle_fingerprint(), "capability": row.capability, "related_source": None,
            "dependencies": (), "display_unit": "", "direction": 0}
  fields.update(changes)
  return SimpleNamespace(**fields)


def test_the_row_on_the_sienna_only():
  owner = Owner()
  (row,) = eps_limit.rows(owner, True)
  assert (row.label, row.value, row.choices, row.default_value) == (
    "Steering force limit", "2250", ("Stock (1500)", "1600", "1800", "2000", "2250"), "2250")
  assert row.available and "flashed EPS" in row.reason
  for car in (CAR.TOYOTA_RAV4_PRIME, CAR.TOYOTA_SIENNA, CAR.TOYOTA_CAMRY_TSS2):
    assert eps_limit.rows(Owner(car), True) == (), car
  assert eps_limit.rows(Owner(key=False), True) == ()        # no SecOC key: openpilot doesn't steer this van


def test_parked_only():
  (row,) = eps_limit.rows(Owner(parked=False), True)
  assert not row.available
  owner = Owner(parked=False)
  assert not eps_limit.apply(owner, request(owner, row, "1600"))
  assert starview_eps.setting() == 2250


def test_choosing_a_limit(files):
  owner = Owner()
  (row,) = eps_limit.rows(owner, True)
  assert not eps_limit.apply(owner, request(owner, row, "1700"))
  assert not eps_limit.apply(owner, request(owner, row, "1600", expected=b"1800"))     # someone changed it meanwhile
  assert eps_limit.apply(owner, request(owner, row, "1600"))
  assert Path(starview_eps.SETTING).read_text() == "1600\n"
  (row,) = eps_limit.rows(owner, True)
  assert row.value == "1600" and row.source == b"1600"
  assert eps_limit.apply(owner, request(owner, row, "Stock (1500)"))
  assert eps_limit.rows(owner, True)[0].value == "Stock (1500)"


def test_after_a_fallback_the_row_says_why_and_a_new_choice_clears_it(files):
  starview_eps.save(1500)
  # a note from before Dec 13's 2250 (no back_to): it always went back to Stock
  Path(starview_eps.FAULT_NOTE).write_text(json.dumps({"time": 1797000000, "limit": 2000, "command": 1520}))
  owner = Owner()
  (row,) = eps_limit.rows(owner, True)
  assert row.value == "Stock (1500)" and row.reason.startswith("Back to Stock (1500) by itself: the EPS faulted")
  assert eps_limit.apply(owner, request(owner, row, "2000"))
  assert starview_eps.fault_note() is None and eps_limit.rows(owner, True)[0].reason == eps_limit.REASON


def test_a_step_back_to_2000_is_shown_too(files):
  starview_eps.save(2000)
  Path(starview_eps.FAULT_NOTE).write_text(json.dumps({"time": 1797000000, "limit": 2250, "back_to": 2000,
                                                       "command": 0}))
  owner = Owner()
  (row,) = eps_limit.rows(owner, True)
  assert row.value == "2000" and row.reason.startswith("Back to 2000 by itself")
  assert "above 2000 (limit 2250)" in row.reason
  assert eps_limit.apply(owner, request(owner, row, "2250"))
  assert starview_eps.fault_note() is None and starview_eps.setting() == 2250
  Path(starview_eps.FAULT_NOTE).write_text(json.dumps({"time": 1797000000, "back_to": 1234}))   # nonsense: Stock
  (row,) = eps_limit.rows(owner, True)
  assert row.reason == eps_limit.REASON                     # the setting isn't Stock, so nothing to explain


def test_the_lateral_controller_may_ask_for_the_limit(files):
  from opendbc.car.toyota.interface import CarInterface
  from openpilot.selfdrive.controls.lib.latcontrol import LatControl

  class Plain(LatControl):
    def update(self, *args):
      pass

  for saved, expected in (("2250", 1.5), ("2000", 2000 / 1500), ("1600", 1600 / 1500), ("1500", 1.0)):
    Path(starview_eps.SETTING).write_text(saved)
    cp = CarInterface.get_params(CAR.TOYOTA_SIENNA_4TH_GEN, {0: {}, 1: {}, 2: {}}, [], False, False, False)
    assert Plain(cp.as_reader(), None, 0.01).steer_max == pytest.approx(expected)
  cp = CarInterface.get_params(CAR.TOYOTA_RAV4_PRIME, {0: {}, 1: {}, 2: {}}, [], False, False, False)
  assert Plain(cp.as_reader(), None, 0.01).steer_max == 1.0


def test_always_on_lateral_still_qualifies(files):
  # Dec 13: the limit in two spare CarParams.flags bits made Toyota AOL's flag check refuse the van (AOL only came on
  # with cruise set). The CarParams card builds for the van must still pass AOL's checks - the SecOC one and the
  # whole decision - at every limit, and with no setting at all (the default).
  from opendbc.car.toyota.interface import CarInterface
  from openpilot.starpilot.car.toyota import aol
  for saved in (None, *(str(v) for v in starview_eps.LIMITS)):
    if saved is None:
      Path(starview_eps.SETTING).unlink(missing_ok=True)
    else:
      Path(starview_eps.SETTING).write_text(saved)
    cp = CarInterface.get_params(CAR.TOYOTA_SIENNA_4TH_GEN, {0: {}, 1: {}, 2: {}}, [], False, False, False)
    cp.secOcKeyAvailable = True
    reader = cp.as_reader()
    assert starview_eps.limit(reader) == (starview_eps.DEFAULT if saved is None else int(saved))
    assert aol.secoc_qualified(reader), saved
    assert aol.qualified(reader), saved


def test_the_hooks_are_in_place():
  latcontrol = (OPENPILOT / "selfdrive/controls/lib/latcontrol.py").read_text()
  assert ("    self.steer_max = 1.0\n    from opendbc.car.toyota import starview_eps  # fork\n" +
          "    self.steer_max = starview_eps.steer_max(CP, self.steer_max)  # fork") in latcontrol
  owner = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  assert ("      rows.extend(low_speed_smoothing.rows(self, configurable))\n" +
          "      from openpilot.starpilot.system.starview import eps_limit  # fork: the flashed Sienna EPS\n" +
          "      rows.extend(eps_limit.rows(self, configurable))  # fork") in owner
  assert ('    if key == "starview:eps_limit":  # fork: the flashed Sienna EPS\n' +
          "      from openpilot.starpilot.system.starview import eps_limit  # fork\n" +
          "      return eps_limit.apply(self, request)  # fork") in owner
