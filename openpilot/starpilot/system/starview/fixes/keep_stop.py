"""Enhanced Stops keeps a stop it has begun through a flash of a car (patch 139, Dec 29, fork fix 11).

Upstream's Enhanced Stops hands over to following as soon as radarState shows any car within 75 m: its whole stop is reset,
whatever that car is. On the owner's red light (Dec 29, 0:16 am) the van was 11 m from the stop line at 8 mph when one
frame showed a "car" 42 m away on the other side of the intersection (model probability 0.51): the stop was gone, and
never came back. At the stop sign before it (0:14 am) such flashes switched the braking off and on 9 times and the van
rolled through at 8 mph, then crept on.

`through` keeps such a car from Enhanced Stops while it has a stop under way, when the car is
- farther than the stop itself by `BEYOND_M` 5 m (it stands or drives past the line), or
- there for less than `FLASH_NS` 0.6 s.
Not once the van is in the turn (blinker on, the wheel 45 degrees in): the line is behind it then.
A stop for a light is only kept while the model itself still sees one (its plan ends within 50 m) and doesn't want to speed
up; a stop sign was seen by the camera and is kept anyway. Following itself never sees any of this: the planner still
brakes for every car as before, whichever wants the lower speed wins. Hook: one line before `self.policy.step(...)` in
longitudinal/enhanced_stop_runtime.py. Drop it when upstream lets a single frame of a car no longer cancel a stop
(test_keep_stop.py's test_upstream_alone_drops_the_stop then fails).
"""
import math
from dataclasses import replace

from openpilot.starpilot.system.starview.turn_curve import supported

BEYOND_M = 5.0
FLASH_NS = 600_000_000
MODEL_GO = 0.1                  # m/s2
TURNING_DEG = 45.0


def _stop_m(policy, frame, model_accel: float) -> float | None:
  """How far ahead the stop under way is; None without one."""
  if frame.standstill or policy.standstill_reason is not None or frame.pedal_override or frame.resume_requested:
    return None
  if frame.blinker and abs(frame.steering_angle_deg) >= TURNING_DEG:
    return None                 # past the line, in the turn: braking there helps nobody
  if policy.waypoint_sign_ns and policy.waypoint_distance is not None and not policy.waypoint_holding:
    return policy.waypoint_distance
  if not policy.forcing:
    return None
  if policy.sign_confirmed or policy.waypoint_sign_ns:
    return policy.distance
  return policy.distance if frame.raw_model_stopped and model_accel < MODEL_GO else None


def through(owner, cp, frame, model_accel: float):
  """enhanced_stop_runtime.py's hook: the frame its policy gets (4th-gen Sienna; any other car's as it is)."""
  if not supported(cp) or not (frame.lead_present or frame.tracking_lead):
    owner.starview_car_since = None
    return frame
  since = getattr(owner, "starview_car_since", None)
  if since is None or not since <= frame.model_ns:
    since = owner.starview_car_since = frame.model_ns
  stop = _stop_m(owner.policy, frame, model_accel)
  if stop is None:
    return frame
  beyond = frame.lead_present and math.isfinite(frame.lead_distance_m) and frame.lead_distance_m > stop + BEYOND_M
  if beyond or frame.model_ns - since < FLASH_NS:
    return replace(frame, lead_present=False, tracking_lead=False, secondary_lead=False)
  return frame
