"""The whole curve in slow turns (patch 103): below 5.6 mph, while openpilot makes a turn, the Sienna steers the curve the
model's push asks for at the real speed instead of at 5.6 mph. openpilot's curvature is positive to the right (patch 108:
the first version had it the other way)."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.starpilot.system.starview import turn_curve as tc

OPENPILOT = Path(__file__).resolve().parents[4]
MPH = 0.44704
LEFT, RIGHT = log.Desire.turnLeft, log.Desire.turnRight


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN):
  return interfaces[fingerprint].get_non_essential_params(fingerprint).as_reader()


def _sm(*, lat=True, pressed=False, gear="drive"):
  cs = car.CarState.new_message(canValid=True, steeringPressed=pressed, gearShifter=gear)
  cc = car.CarControl.new_message(latActive=lat)
  return {"carState": cs, "carControl": cc}


def _frame(curve: tc.TurnCurve, push: float, v: float, desire=RIGHT, sm=None, floor=tc.UPSTREAM_FLOOR):
  """One model frame as modeld makes it: the action from the push with upstream's floor, then the hook."""
  action = log.ModelDataV2.Action.new_message(desiredCurvature=push / max(floor, v) ** 2)
  curve.update(action, {"action": np.array([[push, 0.]], dtype=np.float32)}, v, desire, sm or _sm())
  return action.desiredCurvature


@pytest.fixture
def off_file(tmp_path, monkeypatch):
  path = str(tmp_path / "turn_curve_off")
  monkeypatch.setattr(tc, "OFF_FILE", path)
  return path


def _turn(tmp_path, cp=None):
  return tc.TurnCurve(cp or _cp(), live=False, path=str(tmp_path / "off"))


def test_how_much_of_the_curve_upstream_gives():
  push = 0.5                                       # m/s2
  for mph, share in ((3., 0.288), (4., 0.512), (4.6, 0.677), (5.59, 1.0)):
    v = mph * MPH
    assert tc.upstream_curve(push, v) / tc.full_curve(push, v) == pytest.approx(share, abs=0.005)
  assert tc.upstream_curve(push, 2 * MPH) / tc.full_curve(push, 2 * MPH) == pytest.approx(0.16)   # ours floored at 1 m/s
  assert tc.full_curve(push, 2.5) == tc.upstream_curve(push, 2.5)
  assert tc.full_curve(push, 0.5) == push          # floored at 1 m/s, as before #39182


def test_a_right_turn_from_a_stop_gets_its_whole_curve(tmp_path):
  """At 4 mph with a push for a 40 ft radius: upstream steers half of it; ours eases to all of it in half a second."""
  turn = _turn(tmp_path)
  v = 4 * MPH
  push = 0.082 * v * v                             # right: a positive curve
  first = _frame(turn, push, v)
  assert tc.upstream_curve(push, v) < first < tc.full_curve(push, v)     # a tenth of the way, toward the turn
  for _ in range(9):
    last = _frame(turn, push, v)
  assert last == pytest.approx(0.082, rel=1e-4)
  assert _frame(turn, push, v) == pytest.approx(0.082, rel=1e-4)


def test_left_turns_too_and_never_away_from_the_turn(tmp_path):
  turn = _turn(tmp_path)
  v = 3 * MPH
  for _ in range(10):
    assert _frame(turn, -0.2, v, LEFT) == pytest.approx(tc.full_curve(-0.2, v), rel=1e-4) or turn.amount < 1
  assert _frame(turn, -0.2, v, LEFT) == pytest.approx(tc.full_curve(-0.2, v), rel=1e-4)
  turn = _turn(tmp_path)
  for _ in range(12):                              # a push to the right while turning left: upstream's
    assert _frame(turn, 0.05, v, LEFT) == pytest.approx(tc.upstream_curve(0.05, v), rel=1e-6)
  turn = _turn(tmp_path)
  for _ in range(12):                              # and to the left while turning right
    assert _frame(turn, -0.05, v, RIGHT) == pytest.approx(tc.upstream_curve(-0.05, v), rel=1e-6)


def test_only_while_openpilot_makes_a_turn(tmp_path):
  v, push = 3 * MPH, 0.1
  for desire in (log.Desire.none, log.Desire.laneChangeRight, log.Desire.keepRight):
    turn = _turn(tmp_path)
    for _ in range(12):
      assert _frame(turn, push, v, desire) == pytest.approx(tc.upstream_curve(push, v), rel=1e-6)
  for sm in (_sm(lat=False), _sm(pressed=True), _sm(gear="reverse")):
    turn = _turn(tmp_path)
    for _ in range(12):
      assert _frame(turn, push, v, RIGHT, sm) == pytest.approx(tc.upstream_curve(push, v), rel=1e-6)


def test_only_between_a_crawl_and_5_6_mph(tmp_path):
  turn = _turn(tmp_path)
  for v in (0.2, 2.5, 3.5, 8.):
    for _ in range(12):
      assert _frame(turn, 0.3, v) == pytest.approx(tc.upstream_curve(0.3, v), rel=1e-6)


def test_eases_out_when_the_turn_ends_and_meets_upstream_at_5_6_mph(tmp_path):
  turn = _turn(tmp_path)
  v, push = 2 * MPH, 0.08
  for _ in range(10):
    full = _frame(turn, push, v)
  assert turn.amount == pytest.approx(1.0) and full == pytest.approx(tc.full_curve(push, v))
  out = [_frame(turn, push, v, log.Desire.none) for _ in range(10)]       # the turn desire ends
  steps = np.diff([full, *out])
  assert all(steps < 0) and max(-steps) < 0.11 * (full - tc.upstream_curve(push, v))    # back in 10 even steps
  assert out[-1] == pytest.approx(tc.upstream_curve(push, v), rel=1e-6)
  turn = _turn(tmp_path)
  for _ in range(10):
    _frame(turn, push, v)
  held = [_frame(turn, push, v, RIGHT, _sm(pressed=True)) for _ in range(3)]  # the driver's hands: eases out too
  assert full > held[0] > held[1] > held[2]
  for s in (2.49, 2.4999):
    assert abs(_frame(_turn(tmp_path), push, s) - tc.upstream_curve(push, 2.5)) < 1e-3      # no jump at 5.6 mph


def test_leaves_other_models_alone(tmp_path):
  """Only when upstream's curve is the push over max(2.5 m/s, speed) squared: a v14 catalog model (push / 100), a
  smoothed or filtered action, or no action at all keep theirs."""
  turn = _turn(tmp_path)
  v = 2.
  for _ in range(12):
    assert _frame(turn, 2.0, v, floor=10.) == pytest.approx(2.0 / 100)
  action = log.ModelDataV2.Action.new_message(desiredCurvature=0.05)
  turn.update(action, {}, v, RIGHT, _sm())
  assert action.desiredCurvature == pytest.approx(0.05)


def test_the_switch_and_other_cars(tmp_path):
  v, push = 3 * MPH, 0.1
  off = tmp_path / "off"
  off.write_text("off\n")
  turn = tc.TurnCurve(_cp(), live=False, path=str(off))
  for _ in range(12):
    assert _frame(turn, push, v) == pytest.approx(tc.upstream_curve(push, v), rel=1e-6)
  turn = _turn(tmp_path, _cp(CAR.TOYOTA_RAV4_PRIME))
  assert not turn.supported
  for _ in range(12):
    assert _frame(turn, push, v) == pytest.approx(tc.upstream_curve(push, v), rel=1e-6)


def test_the_sides_of_the_owners_logged_turns(tmp_path):
  """The model's curve as logged in the owner's turns (Dec 16): a left turn -0.0862 / m with the wheel at +209 degrees,
  a right turn +0.0778 / m with the wheel at -194. At 2 m/s each is lifted toward its own turn, never away."""
  v = 2.0
  for desire, logged in ((LEFT, -0.0862), (RIGHT, 0.0778)):
    turn = _turn(tmp_path)
    push = logged * tc.UPSTREAM_FLOOR ** 2           # the push that gave that curve (above 2.5 m/s it is push / v^2)
    for _ in range(10):
      out = _frame(turn, push, v, desire)
    assert out == pytest.approx(tc.full_curve(push, v)) and abs(out) > abs(logged) and out * logged > 0
    assert tc.SIDES[desire] * logged > 0
  controlsd = (OPENPILOT / "selfdrive/controls/controlsd.py").read_text()
  assert "self.curvature = -self.VM.calc_curvature(" in controlsd      # positive to the right, as the wheel's opposite


def _modeld_action():
  """modeld's get_action_from_model as upstream's own test_creep_turn loads modeld's functions (modeld itself needs the
  comma's visionipc)."""
  import ast
  import math
  from openpilot.selfdrive.controls.lib import drive_helpers as dh
  from openpilot.selfdrive.modeld import constants
  path = OPENPILOT / "selfdrive/modeld/modeld.py"
  source = ast.parse(path.read_text())
  function = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == "get_action_from_model")
  values = {t.id: ast.literal_eval(n.value) for n in source.body if isinstance(n, ast.Assign)
            for t in n.targets if isinstance(t, ast.Name) and t.id in ("MIN_LAT_CONTROL_SPEED", "LONG_SMOOTH_SECONDS")}
  namespace = {"np": np, "math": math, "log": log, "Plan": constants.Plan, "ModelConstants": constants.ModelConstants,
               "LAT_SMOOTH_SECONDS": constants.LAT_SMOOTH_SECONDS, **values,
               **{name: getattr(dh, name) for name in ("get_accel_from_plan", "get_curvature_from_plan", "should_stop",
                                                       "smooth_value")}}
  exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), namespace)
  assert values["MIN_LAT_CONTROL_SPEED"] == tc.MIN_SPEED
  return namespace["get_action_from_model"]


def test_upstreams_action_is_what_the_hook_expects():
  """modeld's own action for the shipped model, and the catalog's v15 / v16: the push over max(2.5, v) squared, with
  no smoothing - the form the hook checks for. If upstream changes it, the hook stops acting (and this fails)."""
  from openpilot.selfdrive.modeld.constants import LAT_SMOOTH_SECONDS
  from openpilot.starpilot.models.runner import action_from_outputs
  get_action_from_model = _modeld_action()
  prev = log.ModelDataV2.Action.new_message(desiredCurvature=0.01)
  out = {"action": np.array([[-0.3, 0.2]], dtype=np.float32)}
  for v in (0.8, 1.5, 2.4):
    want = tc.upstream_curve(float(out["action"][0, 0]), v)
    assert get_action_from_model(out, prev, 0.3, 0.3, v).desiredCurvature == pytest.approx(want, rel=1e-6)
    for version in ("v15", "v16"):
      got = action_from_outputs(out, version, prev, 0.3, 0.3, v, LAT_SMOOTH_SECONDS, 0.3).desiredCurvature
      assert got == pytest.approx(want, rel=1e-6)


def test_galaxy_row(off_file):
  class Owner:
    def __init__(self, fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN, driving=True):
      cp = interfaces[fingerprint].get_non_essential_params(fingerprint)
      cp.secOcKeyAvailable = True
      self.cp = cp.as_reader()

    def vehicle_params(self):
      return self.cp

    def vehicle_fingerprint(self):
      return str(self.cp.carFingerprint)

    def authority(self, group):
      return group in ("preferences", "torque")

  def request(owner, row, value):
    return SimpleNamespace(key=tc.KEY, value=value, expected=row.source, vehicle_fingerprint=owner.vehicle_fingerprint(),
                           capability=row.capability, related_source=None, dependencies=(), display_unit="", direction=0)

  owner = Owner()
  (row,) = tc.rows(owner, True)
  assert (row.key, row.value, row.available, row.default_value) == (tc.KEY, "On", True, "On")
  assert tc.apply(owner, request(owner, row, "Off")) and not tc.switched_on()
  (row,) = tc.rows(owner, True)
  assert row.value == "Off"
  assert not tc.apply(owner, request(owner, row, "Maybe"))
  assert tc.apply(owner, request(owner, row, "On")) and tc.switched_on()
  assert tc.rows(Owner(CAR.TOYOTA_RAV4_PRIME), True) == ()


def test_the_hooks_are_in_place():
  modeld = (OPENPILOT / "selfdrive/modeld/modeld.py").read_text()
  assert "from openpilot.starpilot.system.starview.turn_curve import TurnCurve  # fork" in modeld
  assert "  turn_curve = TurnCurve(turn_cp)  # fork\n" in modeld
  # after filter_action and right before prev_action = action (Dec 19 sync: upstream's pull-away creep correction reads
  # the last frame's curve in between, `previous_curvature`, which our line doesn't touch)
  hook = "      turn_curve.update(action, model_output, v_ego, desire, sm)  # fork: the whole curve in slow turns\n"
  assert (hook + "      prev_action = action\n") in modeld
  assert modeld.index("      filter_action(action, prev_action, v_ego, steering_smoothing)\n") < modeld.index(hook)
  owner = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  assert "      rows.extend(turn_curve.rows(self, configurable))  # fork\n" in owner
  assert "      return turn_curve.apply(self, request)  # fork\n" in owner
