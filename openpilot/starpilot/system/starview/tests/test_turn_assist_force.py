"""Turn Assist up to the flashed EPS's limit (patch 102): upstream's assist no longer pulls the Sienna back to 1500."""
import inspect
import itertools
import math
import re
from types import SimpleNamespace

from opendbc.car import structs
from openpilot.starpilot.lateral import ioniq6_policy as p
from openpilot.starpilot.lateral import torque_turn_assist
from openpilot.starpilot.lateral.torque_turn_assist import TorqueTurnAssist
from openpilot.starpilot.system.starview import turn_assist_force as taf

MPH = 0.44704


def test_the_copy_is_still_upstreams_function():
  """turn_assist_force.angle_assist_torque is upstream's assist with only its +-1.0 clip at the limit: re-check at
  every sync. If upstream changed the assist, copy it again (the same transform) rather than editing this test."""
  up = inspect.getsource(p.get_ioniq_6_low_speed_angle_assist_torque).split(") -> float:\n", 1)[1]
  assert up.count("-1.0, 1.0)") == 3, "upstream's assist no longer clips at 1.0 in three places: look again"
  up = re.sub(r"\b(IONIQ_6_[A-Z0-9_]+|_ioniq_6_sigmoid)\b", r"p.\1", up).replace("-1.0, 1.0)", "-limit, limit)")
  ours = inspect.getsource(taf.angle_assist_torque).split(") -> float:\n", 1)[1]
  assert ours.rstrip() == up.rstrip()


def _grid():
  angles = (-400., -180., -60., -12., -4., 0., 3., 9., 45., 150., 420.)
  outputs = (-1.4, -1.0, -0.7, -0.2, 0., 0.1, 0.5, 0.95, 1.0, 1.3)
  speeds = (0., 1., 2.5, 3.3, 5., 8., 15.)
  return itertools.product(angles, angles, outputs, speeds)


def test_at_the_stock_limit_it_is_upstream_exactly():
  for desired, actual, output, v in _grid():
    up = p.get_ioniq_6_low_speed_angle_assist_torque(desired, actual, output, v)
    assert taf.reach(up, desired, actual, output, v, 1.0) == up
    assert taf.angle_assist_torque(desired, actual, output, v, 1.0) == up
    assert taf.reach(up, desired, actual, output, v, float('nan')) == up


def test_it_only_lifts_the_clip():
  """Below the stock 1500 the answer is upstream's; above it, never more than the limit and never less than upstream's."""
  for desired, actual, output, v in _grid():
    up = p.get_ioniq_6_low_speed_angle_assist_torque(desired, actual, output, v)
    ours = taf.reach(up, desired, actual, output, v, 1.5)
    assert abs(ours) <= 1.5 + 1e-9
    if abs(ours) < 1.0 - 1e-9 and abs(up) < 1.0 - 1e-9:
      assert math.isclose(ours, up, abs_tol=1e-12)
    if abs(up) >= 1.0 - 1e-9:
      assert ours * up > 0 and abs(ours) >= abs(up) - 1e-12


class _VM:
  def get_steer_from_curvature(self, curvature, v_ego, roll):
    return curvature * 17.8 * 3.06  # radians at the wheel: a plain bicycle model, enough here


def _cs(v_mph, angle_deg):
  cs = structs.CarState()
  cs.vEgo = v_mph * MPH
  cs.steeringAngleDeg = angle_deg
  cs.gearShifter = structs.CarState.GearShifter.drive
  return cs


PARAMS = SimpleNamespace(roll=0., angleOffsetDeg=0.)


def test_a_sharp_turn_keeps_its_2250_through_the_hook():
  """The hook in upstream's torque_turn_assist.py: a right turn onto another street at 6 mph, the wheel short of
  where it should be. The controller asks 1.3 (1950); upstream's assist made it 1.0 (1500)."""
  assist = TorqueTurnAssist(SimpleNamespace(minSteerSpeed=0., brand='toyota'))
  curvature = -0.08                        # a 40 ft radius, to the right (openpilot's sign: right is negative)
  cs = _cs(6., 150.)                       # the wheel at 150 deg, the turn needs ~250 (the assist's own signs)
  stock = assist.apply(cs, _VM(), PARAMS, curvature, -1.3, 1.0)
  sienna = assist.apply(cs, _VM(), PARAMS, curvature, -1.3, 1.5)
  assert stock == -1.0                     # upstream at the stock limit: unchanged by us
  assert -1.5 <= sienna < -1.3             # ours: the controller's 1950 plus the assist, at most 2250
  assert "turn_assist_force.reach(" in inspect.getsource(torque_turn_assist)


def test_the_outer_limit_still_holds():
  assist = TorqueTurnAssist(SimpleNamespace(minSteerSpeed=0., brand='toyota'))
  assert assist.apply(_cs(4., 100.), _VM(), PARAMS, -0.1, -1.49, 1.5) >= -1.5
  assert assist.apply(_cs(4., 100.), _VM(), PARAMS, -0.1, -1.49, 1.0) == -1.0


def test_off_while_the_driver_steers_or_stopped():
  assist = TorqueTurnAssist(SimpleNamespace(minSteerSpeed=0., brand='toyota'))
  cs = _cs(6., 150.)
  cs.steeringPressed = True
  assert assist.apply(cs, _VM(), PARAMS, -0.08, -1.3, 1.5) == -1.3
  cs = _cs(0., 150.)
  cs.standstill = True
  assert assist.apply(cs, _VM(), PARAMS, -0.08, -1.3, 1.5) == -1.3
