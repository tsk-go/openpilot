"""The torque wheel's full scale ("epsMax", fork patch 101): the drive's steering limit, from the flashed Sienna EPS's
setting (read only), 1500 on any other car."""
import json
from pathlib import Path

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota import starview_eps
from opendbc.car.toyota.values import CAR
from opendbc.car.structs import car
from openpilot.cereal import messaging
from openpilot.starpilot.system.starview import starviewd, torque_scale as ts


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
  monkeypatch.setattr(starview_eps, "SETTING", str(tmp_path / "eps_limit"))
  monkeypatch.setattr(starview_eps, "FAULT_NOTE", str(tmp_path / "eps_limit_fault.json"))
  return tmp_path


def car_params(model=CAR.TOYOTA_SIENNA_4TH_GEN):
  """As starviewd reads it: the CarParams param's bytes, back through messaging."""
  cp = interfaces[model].get_non_essential_params(model)
  cp.secOcKeyAvailable = True
  data = cp.to_bytes()
  return lambda: messaging.log_from_bytes(data, car.CarParams)


def write(files, value):
  (files / "eps_limit").write_text(f"{value}\n")


def test_the_sienna_gets_its_setting_and_other_cars_1500(files):
  keeper = ts.TorqueScale()
  assert keeper.get(car_params(), False, now=0) == 2250                # no file = the default, 2250
  write(files, 2000)
  assert keeper.get(car_params(), False, now=1) == 2250                # read at most every 5 s
  assert keeper.get(car_params(), False, now=5) == 2000
  for model in (CAR.TOYOTA_RAV4_PRIME, CAR.TOYOTA_SIENNA, CAR.TOYOTA_CAMRY_TSS2):
    assert ts.TorqueScale().get(car_params(model), False, now=0) == 1500, model
  assert ts.TorqueScale().get(lambda: None, False, now=0) == 1500      # never drove: no CarParams


def test_a_drive_keeps_the_limit_it_started_with(files):
  keeper = ts.TorqueScale()
  assert keeper.get(car_params(), True, now=0, wall=1000.) == 2250
  write(files, 1800)                                                   # Galaxy, in Park with the car on: next start
  assert keeper.get(car_params(), True, now=5, wall=1005.) == 2250
  assert keeper.get(car_params(), False, now=10, wall=1010.) == 1800   # car off: the setting
  assert keeper.get(car_params(), True, now=15, wall=1015.) == 1800    # the next drive starts with it


def test_the_fallback_lowers_it_at_once(files):
  keeper = ts.TorqueScale()
  assert keeper.get(car_params(), True, now=0, wall=1000.) == 2250
  starview_eps._fall_back({"time": 1003., "limit": 2250, "back_to": 2000, "command": 2010})   # card's own writer
  assert keeper.get(car_params(), True, now=5, wall=1005.) == 2000
  # a note from an earlier drive doesn't lower a new one
  (files / "eps_limit_fault.json").write_text(json.dumps({"time": 500., "limit": 2250, "back_to": 1500}))
  write(files, 2250)
  fresh = ts.TorqueScale()
  assert fresh.get(car_params(), True, now=0, wall=1000.) == 2250
  for bad in ('{"time": "x", "back_to": 1500}', '{"back_to": 1500}', '{"time": 1001, "back_to": 1700}', '[1]', 'no'):
    (files / "eps_limit_fault.json").write_text(bad)
    assert ts.TorqueScale().get(car_params(), True, now=0, wall=1000.) == 2250, bad


def test_the_eps_module_is_only_read():
  src = Path(ts.__file__).read_text()
  for writer in ("save(", "_fall_back(", "clear_fault_note(", "open("):
    assert writer not in src, writer


def test_starviewd_sends_it():
  src = Path(starviewd.__file__).read_text()
  assert "self.torque_scale = torque_scale.TorqueScale()" in src
  assert "epsMax=torque_scale.for_hub(self)" in src
  assert ts.for_hub(object()) == 1500
