"""Fork fix 10: the learned steering values stay when an update changes CarParams' format. Through upstream's own cache,
start-up retirement rule, card's save and the three learners' own loading."""
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

try:
  import rednose.helpers.ekf_sym_pyx  # noqa: F401
except ImportError:   # built on the comma only; just the loading is tested here, not the filter
  for name in ("rednose", "rednose.helpers", "rednose.helpers.kalmanfilter", "rednose.helpers.ekf_sym_pyx"):
    sys.modules.setdefault(name, ModuleType(name))
  sys.modules["rednose.helpers.kalmanfilter"].KalmanFilter = object
  sys.modules["rednose.helpers.ekf_sym_pyx"].EKF_sym_pyx = object

from opendbc.car.car_helpers import interfaces
from opendbc.car.structs import car
from opendbc.car.toyota.values import CAR
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.locationd import lagd, paramsd, torqued
from openpilot.starpilot.schema_cache import get_cache, put_cache
from openpilot.starpilot.system.starview.fixes import keep_learned

OPENPILOT = Path(__file__).resolve().parents[4]


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN):
  return interfaces[fingerprint].get_non_essential_params(fingerprint)


@pytest.fixture
def params(tmp_path, monkeypatch):
  monkeypatch.setattr(keep_learned, "NOTE", str(tmp_path / "sv" / "last_car.json"))
  with OpenpilotPrefix():
    yield Params()


def start(params, cp):
  """What card does as it starts, in its order (test_the_hooks_are_in_place checks the lines)."""
  from openpilot.selfdrive.car.card import Car
  Car.save_previous_car_params(SimpleNamespace(params=params, CP=cp))
  params.put("CarParams", cp.to_bytes(), block=True)
  put_cache(params, "CarParamsPersistent", cp, block=True)


def learn(params, factor=1.61):
  m = messaging.new_message("vehicleParameters")
  m.vehicleParameters.steerRatio, m.vehicleParameters.stiffnessFactor, m.vehicleParameters.angleOffsetAverageDeg = 15.1, 1.02, -.6
  put_cache(params, "LiveParametersV2", m, block=True)
  m = messaging.new_message("lateralDelay")
  m.lateralDelay.lateralDelayEstimate, m.lateralDelay.validBlocks, m.lateralDelay.version = .42, 30, lagd.VERSION
  put_cache(params, "LiveDelay", m, block=True)
  m = messaging.new_message("lateralTorqueParameters")
  t = m.lateralTorqueParameters
  t.version, t.valid, t.latAccelFactorFiltered, t.latAccelOffsetFiltered, t.frictionCoefficientFiltered, t.decay = torqued.VERSION, True, factor, .01, .12, 100.
  t.points = [[.2, .3], [.1, .15]]
  put_cache(params, "LiveTorqueParameters", m, block=True)


def loaded(params, cp):
  reader = cp.as_reader()
  ratio, _, offset, _ = paramsd.retrieve_initial_vehicle_params(params, reader, False, False)
  lag = lagd.retrieve_initial_lag(params, reader)
  torque = torqued.TorqueEstimator(reader)
  return round(ratio, 2), round(offset, 2), None if lag is None else round(lag[0], 2), round(torque.filtered_params["latAccelFactor"].x, 2), len(torque.filtered_points)


def update_changes_car_params(params):
  """state_migration retires these when their format changed; the learners' own caches stay."""
  text = (OPENPILOT / "starpilot/state_migration.py").read_text()
  assert "reconstructible = {'CarParamsCache', 'CarParamsPersistent', 'CarParamsPrevRoute'}" in text
  for key in ("CarParamsCache", "CarParamsPersistent", "CarParamsPrevRoute"):
    params.remove(key)


LEARNED = (15.1, -.6, .42, 1.61, 2)
NOTHING = (15.6, 0., None, 1.7, 0)


def test_the_learned_values_stay_through_such_an_update(params):
  start(params, _cp())
  learn(params)
  start(params, _cp())
  assert loaded(params, _cp()) == LEARNED                                       # an ordinary start
  update_changes_car_params(params)
  start(params, _cp())
  assert loaded(params, _cp()) == LEARNED
  start(params, _cp())
  assert loaded(params, _cp()) == LEARNED                                       # and the one after it


def test_without_ours_they_were_lost(params, monkeypatch):
  start(params, _cp())
  learn(params)
  update_changes_car_params(params)
  monkeypatch.setattr(keep_learned, "previous", lambda cp, saved: saved)
  start(params, _cp())
  assert loaded(params, _cp()) == NOTHING


def test_another_car_or_no_note_is_upstreams(params):
  start(params, _cp(CAR.TOYOTA_RAV4_PRIME))
  learn(params)
  update_changes_car_params(params)
  start(params, _cp())
  assert get_cache(params, "CarParamsPrevRoute") is None and loaded(params, _cp()) == NOTHING
  update_changes_car_params(params)
  Path(keep_learned.NOTE).unlink()
  start(params, _cp())
  assert get_cache(params, "CarParamsPrevRoute") is None


def test_a_real_record_is_used_as_it_is(params):
  other = _cp(CAR.TOYOTA_RAV4_PRIME)
  start(params, other)
  start(params, _cp())
  with car.CarParams.from_bytes(get_cache(params, "CarParamsPrevRoute")) as last:
    assert last.carFingerprint == CAR.TOYOTA_RAV4_PRIME                       # the comma moved to another car: nothing kept


def test_another_force_tune_drops_only_the_force_values(params):
  start(params, _cp())
  learn(params)
  update_changes_car_params(params)
  new = _cp()
  new.lateralTuning.torque.latAccelFactor = 2.1                                # an update with another factor for the van
  start(params, new)
  ratio, offset, lag, factor, points = loaded(params, new)
  assert (ratio, offset, lag, factor, points) == (15.1, -.6, .42, 2.1, 0)


@pytest.mark.parametrize("text", ("", "{", "[]", '{"car": "TOYOTA_SIENNA_4TH_GEN"}', '{"car": "TOYOTA_SIENNA_4TH_GEN", "torque": [NaN, 1]}'))
def test_a_broken_note_is_no_note(params, text):
  Path(keep_learned.NOTE).parent.mkdir(parents=True)
  Path(keep_learned.NOTE).write_text(text)
  assert keep_learned.previous(_cp(), None) is None
  assert json.loads(Path(keep_learned.NOTE).read_text())["torque"] == pytest.approx([1.7, .14])


def test_nothing_goes_into_car_params(params):
  cp = _cp()
  before = cp.to_bytes()
  keep_learned.previous(cp, None)
  keep_learned.previous(cp, None)
  assert _cp().to_bytes() == before and keep_learned.previous(None, b"x") == b"x"


def test_only_the_4th_gen_sienna_starts_from_the_measured_ratio():
  assert keep_learned.starting_ratio(_cp(), 17.8) == 15.6
  assert keep_learned.starting_ratio(_cp(CAR.TOYOTA_RAV4_PRIME), 16.) == 16.
  assert keep_learned.starting_ratio(_cp(CAR.TOYOTA_SIENNA), 15.5) == 15.5


def test_the_hooks_are_in_place():
  card = (OPENPILOT / "selfdrive/car/card.py").read_text()
  assert 'prev_cp = keep_learned.previous(getattr(self, "CP", None), prev_cp)  # fork fix 10' in card
  assert card.index("      self.save_previous_car_params()\n\n    self.vehicle_startup") < card.index('self.params.put("CarParams", cp_bytes, block=True)')
  text = (OPENPILOT / "selfdrive/locationd/paramsd.py").read_text()
  assert text.index("steer_ratio = keep_learned.starting_ratio(CP, steer_ratio)  # fork fix 10") < text.index("  retrieve_success = False\n")
