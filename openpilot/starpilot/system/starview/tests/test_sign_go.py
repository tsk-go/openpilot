"""At a stop sign the van goes by itself again after a full stop (patch 141), through upstream's real policy and runtime."""
from types import SimpleNamespace as NS

import pytest

from openpilot.starpilot.longitudinal.enhanced_stop import EnhancedStop, vehicle_tune
from openpilot.starpilot.longitudinal.tests.test_force_stop import frame
from openpilot.starpilot.system.starview import sign_go
from openpilot.starpilot.system.starview.tests.test_keep_stop import OPENPILOT, OTHER, SIENNA

GO = {"horizon_m": 60., "model_should_stop": False, "accel": .3}


class Van:
  """Stopping, then standing. `sign`: the camera saw a stop sign on the way (`waypoint`: with a stop in the model's plan)."""
  def __init__(self, sign=True, waypoint=True, cp=SIENNA, ours=True, **always):
    self.owner, self.cp, self.ours, self.always, self.waypoint = NS(policy=EnhancedStop()), cp, ours, always, waypoint
    self.events = []
    self.owner.starview_sign_go = sign_go.SignGo(lambda name, **kw: self.events.append((name, kw)))
    self.tune, self.tick = vehicle_tune(str(cp.carFingerprint)), 0
    v, to = 5., 20.
    while v > 0:
      to, v = max(to - v * .05, 0.), max(v - .035, 0.)
      kw = {"sign": True, "light": False, "vision_distance_m": to} if sign and to > 5. else {"light": not sign}
      self.step(-.7, speed_mps=v, horizon_m=to, standstill=v == 0, model_should_stop=v < .6, raw_model_stopped=True,
                slow_point_m=to if sign and waypoint else None, acceleration_mps2=-.7, model_acceleration_mps2=-.7, **kw)
    assert self.plan.forcing

  def step(self, accel, **changes):
    f = frame(self.tick, **({"model_sign_waypoint": self.waypoint, "actuator_delay_s": .5, "follow_model_stop": True} | self.always | changes))
    self.tick += 1
    if self.ours:
      f = sign_go.through(self.owner, self.cp, f, accel)
    self.plan = self.owner.policy.step(f, self.tune)
    return self.plan

  def stand(self, seconds, accel=-.09, **changes):
    """Whether the hold is on, frame by frame."""
    return [self.step(accel, **({"speed_mps": 0., "standstill": True, "light": False, "horizon_m": 10., "model_should_stop": True,
                                 "raw_model_stopped": changes.get("horizon_m", 10.) < 50., "acceleration_mps2": 0.} | changes)).should_stop
            for _ in range(round(seconds * 20))]


def go(van, seconds, **changes):
  kw = GO | changes
  return van.stand(seconds, kw.pop("accel"), **kw)


@pytest.mark.parametrize("waypoint", [True, False])
def test_goes_when_the_model_wants_to_after_two_seconds(waypoint):
  van = Van(waypoint=waypoint)
  held = go(van, 4.)
  assert 1.9 <= sum(held) / 20 <= 2.2 and held == sorted(held, reverse=True)       # a full stop first, then gone for good
  assert not van.plan.resume_override                                             # let go, not pushed
  assert [kw["what"] for _, kw in van.events] == ["hold", "go"]


def test_upstream_alone_waits_for_the_driver():
  """When this fails upstream lets a stop sign go by itself: drop ours."""
  assert all(go(Van(ours=False), 30.))


def test_stays_as_long_as_the_model_wants_to_stay():
  van = Van()
  assert all(van.stand(20.))
  held = go(van, 2.)
  assert .25 <= sum(held) / 20 <= .4                                               # stood long enough: 0.3 s to be sure


def test_a_flicker_isnt_wanting_to_go():
  van = Van()
  van.stand(3.)
  for _ in range(20):
    assert all(go(van, .2)) and all(van.stand(.1))
  for almost in ({"accel": .02}, {"horizon_m": 20.}, {"model_should_stop": True}, {"perception_available": False}):
    assert all(go(van, 2., **almost)), almost


def test_the_same_sign_isnt_stopped_for_again():
  van = Van()
  go(van, 3.)
  for i in range(100):
    plan = van.step(.5, speed_mps=.1 + i * .04, horizon_m=60., raw_model_stopped=False, light=False, sign=i < 20, slow_point_m=None,
                    acceleration_mps2=.8, vision_distance_m=3. if i < 20 else None)
    assert not plan.forcing and not plan.should_stop, i


def test_the_drivers_tap_still_works():
  van = Van()
  van.stand(1.)
  assert not any(van.stand(.05, pedal_override=True)) and not any(van.stand(1.))
  assert [kw["what"] for _, kw in van.events] == ["hold", "driver"]


def test_always_hold_and_other_cars_are_upstreams():
  assert all(go(Van(always_hold=True), 10.))
  assert all(go(Van(cp=OTHER), 10.))


def test_a_red_light_is_upstreams():
  a, b = Van(sign=False), Van(sign=False, ours=False)
  assert a.stand(3.) == b.stand(3.) and go(a, 3.) == go(b, 3.) and not a.events
  assert not a.plan.should_stop


def test_through_the_real_runtime(tmp_path):
  """The runtime's own frames: a sign seen at a stop, the model waiting, then going."""
  from unittest.mock import patch
  from openpilot.common.params import Params
  from openpilot.starpilot.longitudinal.enhanced_stop_runtime import EnhancedStopRuntime
  from openpilot.starpilot.longitudinal.tests.test_force_stop_runtime import DRIVE, Frame
  params = Params(str(tmp_path))
  params.put_bool('QOLLongitudinal', True, block=True)
  params.put_bool('ForceStops', True, block=True)
  owner, held = EnhancedStopRuntime(params), []
  for tick in range(240):
    stopped, wants = tick >= 60, tick >= 160
    sm = Frame(tick, horizon=60. if wants else 8., stopped=stopped)
    v = 0. if stopped else max(4. - tick * .065, .1)
    sm['carState'].vEgo = v
    sm['modelV2'].velocity.x = [.4 * i for i in range(33)] if wants else [max(v - .3 * i, 0.) for i in range(33)]
    sm['modelV2'].action.shouldStop = not wants and v < .6
    sm['modelV2'].action.desiredAcceleration = .3 if wants else -.3
    with patch.object(owner.vision_stop, 'observe_message', return_value=sm.stamp if tick < 50 else 0):
      owner.vision_stop.distance_m = 6.
      plan = owner.sample(sm, SIENNA, now_ns=sm.stamp + 1_000_000, now_boot_ns=sm.stamp + 2_001_000_000, drive_id=DRIVE, follow_seconds=1.45, traffic_mode=False)
    held.append(plan.should_stop and plan.manual_hold)
  assert all(held[70:160]) and not any(held[170:])


def test_the_hook_is_in_place():
  runtime = (OPENPILOT / "starpilot/longitudinal/enhanced_stop_runtime.py").read_text()
  assert "from openpilot.starpilot.system.starview import sign_go  # fork" in runtime
  assert ("      frame = sign_go.through(self, cp, frame, float(model.action.desiredAcceleration))  # fork: goes by itself again after a stop sign\n" +
          "      self.plan = self.policy.step(frame, tune, offset_ft)\n") in runtime
