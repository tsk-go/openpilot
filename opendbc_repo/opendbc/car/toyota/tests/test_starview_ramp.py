"""The 4th-gen Sienna's faster force ramp at low speed (starview_ramp.py, patch 126): off by default, 25 a frame up to
20 mph and upstream's 15 from 25 mph, everything else still starview_eps's, its fallback, CarParams untouched, and the
panda's own ceiling around it (the panda's side: safety/tests/test_toyota_starview.py)."""
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendbc.car.lateral import apply_meas_steer_torque_limits
from opendbc.car.toyota import starview_eps, starview_ramp
from opendbc.car.toyota.carcontroller import CarController
from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR, DBC

TOYOTA = Path(starview_ramp.__file__).parent
MPH = 0.44704


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
  monkeypatch.setattr(starview_eps, "SETTING", str(tmp_path / "eps_limit"))
  monkeypatch.setattr(starview_eps, "FAULT_NOTE", str(tmp_path / "eps_limit_fault.json"))
  monkeypatch.setattr(starview_ramp, "ON_FILE", str(tmp_path / "fast_ramp_on"))
  monkeypatch.setattr(starview_ramp, "FAULT_NOTE", str(tmp_path / "fast_ramp_fault.json"))
  return tmp_path


def params(car=CAR.TOYOTA_SIENNA_4TH_GEN):
  return CarInterface.get_params(car, {0: {}, 1: {}, 2: {}}, [], False, False, False)


def controller(car=CAR.TOYOTA_SIENNA_4TH_GEN):
  cp = params(car)
  return CarController(DBC[cp.carFingerprint], cp)


def car_state(mph=5., fault=False, rate=0., raw=None):
  return SimpleNamespace(out=SimpleNamespace(steerFaultTemporary=fault, steeringRateDeg=rate, vEgo=mph * MPH,
                                             vEgoRaw=(mph if raw is None else raw) * MPH))


def climb(limits, mph, frames, request=2250, last=0, **state):
  """The car controller's own loop with the EPS following the command."""
  seen = []
  for _ in range(frames):
    last = apply_meas_steer_torque_limits(request, last, last, limits)
    limits.note(car_state(mph, **state), last)
    seen.append(last)
  return seen


def test_off_by_default_and_then_nothing_changes(files):
  limits = controller().eps_limits
  assert not starview_ramp.switched_on() and not limits.fast
  seen = climb(limits, 5., 200)
  assert max(b - a for a, b in zip([0] + seen, seen, strict=False)) == 15 and seen.index(2250) == 149      # 1.5 s


def test_on_the_force_is_there_in_0_9_s_below_20_mph(files):
  assert starview_ramp.switch(True) and starview_ramp.switched_on()
  limits = controller().eps_limits
  assert limits.STEER_DELTA_UP == 15                      # no speed yet: upstream's
  seen = climb(limits, 5., 200)
  assert max(b - a for a, b in zip([0] + seen, seen, strict=False)) == 25 and seen.index(2250) == 90      # 0.91 s
  assert (limits.STEER_MAX, limits.STEER_DELTA_DOWN, limits.STEER_ERROR_MAX) == (2250, 25, 350)


def test_the_rate_by_speed():
  assert [starview_ramp.step_up(mph * MPH, 15) for mph in (0., 10., 20., 22.4, 24.9, 25., 60.)] == [25, 25, 25, 20, 15, 15, 15]
  for bad in (None, -1., float("nan"), float("inf")):
    assert starview_ramp.step_up(bad, 15) == 15
  steps = [starview_ramp.step_up(mph / 10 * MPH, 15) for mph in range(0, 400)]
  assert steps == sorted(steps, reverse=True) and set(steps) <= set(range(15, 26))


def test_the_faster_of_the_two_speeds_counts(files):
  starview_ramp.switch(True)
  limits = controller().eps_limits
  limits.note(car_state(5., raw=26.), 0)
  assert limits.STEER_DELTA_UP == 15
  limits.note(car_state(26., raw=5.), 0)
  assert limits.STEER_DELTA_UP == 15
  limits.note(car_state(5.), 0)
  assert limits.STEER_DELTA_UP == 25


def test_only_the_4th_gen_sienna(files):
  starview_ramp.switch(True)
  for car in (CAR.TOYOTA_RAV4_PRIME, CAR.TOYOTA_SIENNA, CAR.TOYOTA_COROLLA_TSS2, CAR.TOYOTA_CAMRY_TSS2):
    limits = controller(car).eps_limits
    limits.note(car_state(5.), 0)
    assert not limits.fast and limits.STEER_DELTA_UP == limits._limits.STEER_DELTA_UP, car


def test_nothing_goes_into_carparams(files):
  off = params().to_bytes()
  starview_ramp.switch(True)
  assert params().to_bytes() == off
  assert "starview_ramp" not in (TOYOTA / "interface.py").read_text()


def test_the_limits_own_fallback_still_works_through_it(files):
  starview_ramp.switch(True)
  limits = controller().eps_limits
  climb(limits, 5., 60, request=1400)
  climb(limits, 5., 60, request=2015, last=1400)
  for _ in range(starview_eps.FAULT_FRAMES - 5):
    limits.note(car_state(5.), 2015)
  limits.note(car_state(5., fault=True), 0)
  assert limits.STEER_MAX == 2000 and limits.fell_back


def wait_for(path):
  for _ in range(200):
    if Path(path).exists():
      return json.loads(Path(path).read_text())
    time.sleep(0.01)
  return None


def test_a_fault_while_the_force_builds_faster_ends_it(files):
  starview_ramp.switch(True)
  limits = controller().eps_limits
  climb(limits, 8., 30)
  assert limits.STEER_DELTA_UP == 25
  limits.note(car_state(8., fault=True), 0)
  assert not limits.fast and limits.STEER_DELTA_UP == 15
  note = wait_for(starview_ramp.FAULT_NOTE)
  assert note["speed_mps"] == pytest.approx(8 * MPH, abs=0.01) and not starview_ramp.switched_on()
  assert limits.STEER_MAX == 2250                          # 750: far under the limit's own fault levels
  assert not controller().eps_limits.fast                  # the next start too


def test_other_faults_change_nothing(files):
  starview_ramp.switch(True)
  limits = controller().eps_limits
  climb(limits, 8., 30)
  limits.note(car_state(8., fault=True, rate=150.), 0)     # the wheel spinning: the EPS's fast-steering check
  limits.note(car_state(8.), 0)
  climb(limits, 40., 30, request=300)                      # at 40 mph the steps are upstream's
  limits.note(car_state(40., fault=True), 0)
  assert limits.fast and starview_ramp.switched_on() and starview_ramp.fault_note() is None


def test_a_change_of_direction_counts_as_a_step_from_zero(files):
  starview_ramp.switch(True)
  limits = controller().eps_limits
  limits.note(car_state(5.), -5)
  limits.frames_since_fast = 99
  limits.note(car_state(5.), 10)                           # upstream may do this too
  assert limits.frames_since_fast == 100
  limits.note(car_state(5.), -20)
  assert limits.frames_since_fast == 0


def test_openpilot_is_back_at_15_before_the_pandas_edge():
  header = (TOYOTA.parents[1] / "safety/modes/toyota_starview.h").read_text()
  edge = float(re.search(r"vehicle_speed\.max <= \(int\)\(([\d.]+) \* VEHICLE_SPEED_FACTOR\)", header).group(1))
  assert starview_ramp.NORMAL_SPEED * 1.1 < edge < 13.
  assert f"#define TOYOTA_STARVIEW_RATE_UP(stock) (TOYOTA_STARVIEW_SLOW() ? {starview_ramp.FAST} : (stock))" in header


def test_the_hook_is_in_place():
  controller_py = (TOYOTA / "carcontroller.py").read_text()
  lines = controller_py.splitlines()
  at = next(i for i, line in enumerate(lines) if "starview_eps.Limits(self.CP, self.params)" in line)
  assert lines[at + 1] == "    from opendbc.car.toyota import starview_ramp  # fork"
  assert lines[at + 2].startswith("    self.eps_limits = starview_ramp.Limits(self.CP, self.eps_limits)  # fork")
