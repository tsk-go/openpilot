"""Enhanced Stops keeps a stop it has begun through a flash of a car (patch 139, fork fix 11), through upstream's real policy."""
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from openpilot.starpilot.longitudinal.enhanced_stop import EnhancedStop, vehicle_tune
from openpilot.starpilot.longitudinal.tests.test_force_stop import frame
from openpilot.starpilot.system.starview.fixes import keep_stop

OPENPILOT = Path(__file__).resolve().parents[4]
SIENNA = interfaces[CAR.TOYOTA_SIENNA_4TH_GEN].get_non_essential_params(CAR.TOYOTA_SIENNA_4TH_GEN)
OTHER = interfaces[CAR.TOYOTA_RAV4_PRIME].get_non_essential_params(CAR.TOYOTA_RAV4_PRIME)
CAR_42M = dict(lead_present=True, lead_distance_m=42., lead_speed_mps=3.5)


class Stops:
  """Rolling up to a light: 8 m/s, the model's plan ending ever nearer."""
  def __init__(self, cp=SIENNA, ours=True):
    self.owner, self.cp, self.ours = NS(policy=EnhancedStop()), cp, ours
    self.tune, self.tick, self.to_go, self.v = vehicle_tune(str(cp.carFingerprint)), 0, 45., 8.

  def step(self, accel=-.7, **changes):
    self.to_go = max(self.to_go - self.v * .05, 0.)
    f = frame(self.tick, **({"speed_mps": self.v, "horizon_m": self.to_go, "raw_model_stopped": self.to_go < 50., "follow_model_stop": True} | changes))
    self.tick += 1
    if self.ours:
      f = keep_stop.through(self.owner, self.cp, f, accel)
    return self.owner.policy.step(f, self.tune)

  def approach(self, n=60):
    for _ in range(n):
      plan = self.step()
    assert plan.forcing
    return self


def test_upstream_alone_drops_the_stop():
  """One frame of a car 42 m away, beyond the intersection: when this fails upstream has fixed it, drop ours."""
  stops = Stops(ours=False).approach()
  assert not stops.step(**CAR_42M).forcing


def test_a_car_on_the_other_side_of_the_intersection_doesnt_cancel_it():
  stops = Stops().approach()
  ceiling = [stops.step(**CAR_42M).speed_ceiling_mps for _ in range(30)]           # however long it is there
  assert all(c is not None for c in ceiling) and all(b <= a for a, b in zip(ceiling, ceiling[1:], strict=False))


def test_a_flash_of_a_nearer_car_doesnt_either_but_a_real_one_takes_over():
  stops = Stops().approach()
  near = dict(lead_present=True, lead_distance_m=12., lead_speed_mps=2.)
  assert all(stops.step(**near).forcing for _ in range(6)) and stops.step().forcing
  held = [stops.step(**near).forcing for _ in range(20)]
  assert held[:11] == [True] * 11 and held[-5:] == [False] * 5                      # 0.6 s, then upstream's following


def test_the_stop_sign_the_camera_saw():
  owner = NS(policy=EnhancedStop())
  tune, sign = vehicle_tune(str(SIENNA.carFingerprint)), dict(model_sign_waypoint=True, light=False, horizon_m=40., acceleration_mps2=-.5,
                                                           model_acceleration_mps2=-.5, actuator_delay_s=.5, speed_mps=5.)
  for ours in (False, True):
    owner.policy = EnhancedStop()
    plans = []
    for tick in range(40):
      car = CAR_42M if tick in (20, 21) else {}
      f = frame(tick, sign=tick < 10, slow_point_m=16. if tick < 12 else None, **sign, **car)
      plans.append(owner.policy.step(keep_stop.through(owner, SIENNA, f, .3) if ours else f, tune))
    assert plans[15].forcing and plans[-1].forcing == ours and plans[21].forcing == ours


@pytest.mark.parametrize("case", ["the model goes", "the light is gone", "in the turn", "gas", "standing", "another car", "no stop"])
def test_otherwise_upstreams(case):
  stops = Stops(OTHER if case == "another car" else SIENNA)
  if case != "no stop":
    stops.approach()
  kw = {"the light is gone": dict(raw_model_stopped=False, horizon_m=80.), "in the turn": dict(blinker=True, steering_angle_deg=60.),
        "gas": dict(pedal_override=True), "standing": dict(standstill=True, speed_mps=0.)}.get(case, {})
  f = frame(stops.tick, **({"speed_mps": 8., "horizon_m": 20., "raw_model_stopped": True} | CAR_42M | kw))
  assert keep_stop.through(stops.owner, stops.cp, f, .5 if case == "the model goes" else -.5) is f


def test_the_hook_is_in_place():
  runtime = (OPENPILOT / "starpilot/longitudinal/enhanced_stop_runtime.py").read_text()
  assert "from openpilot.starpilot.system.starview.fixes import keep_stop  # fork" in runtime
  assert ("      frame = keep_stop.through(self, cp, frame, float(model.action.desiredAcceleration))  # fork: a flash of a car doesn't cancel a stop\n" +
          "      frame = sign_go.through(self, cp, frame, float(model.action.desiredAcceleration))  # fork: goes by itself again after a stop sign\n" +
          "      self.plan = self.policy.step(frame, tune, offset_ft)\n") in runtime
