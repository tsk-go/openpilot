"""At a stop sign the van goes by itself again after a full stop (patch 141, Dec 29; the owner on having to tap the gas
there: "No way! It's supposed to be automatically"; then, told that the tap is the only check for cars from the sides:
"Yes. I'll keep watching stop signs like I always do").

Upstream's Enhanced Stops lets a red light go by itself (the model sees the way clear for 0.75 s, or after 2 s it is the
model's again), but holds at a stop sign until the driver presses the gas or RES. He hardly ever met that hold: his stops
at signs were cancelled by flashes of a car (fixes/keep_stop.py, patch 139).

Here, at a sign's hold: once the van has stood still for `STAND_NS` 2 s and the driving model itself wants to go for
`GO_NS` 0.3 s in a row (no stop asked, at least `GO_ACCEL` 0.05 m/s2, a plan at least `REACH_M` 30 m long), the hold is let
go the way a tap on the gas does it (upstream's own release: the same sign isn't stopped for again for 10 s). It never
pushes: without the model wanting to go the van stays, and the tap works as before - in his logs the model has sat at a
stop for 18 s without wanting to go. The planner still brakes for every car it sees.

Not with Galaxy's "Always Hold Enhanced Stops" on (then every stop waits for the driver), and red lights are upstream's.
4th-gen Sienna. Hook: longitudinal/enhanced_stop_runtime.py, one line after keep_stop's. Logs `starview.sign_go` hold /
go / driver with how long the van stood.
"""
from dataclasses import replace

from openpilot.starpilot.system.starview.turn_curve import supported

STAND_NS = 2_000_000_000
GO_NS = 300_000_000
GO_ACCEL = 0.05                 # m/s2
REACH_M = 30.0


class SignGo:
  def __init__(self, log_event=None):
    self._log = log_event
    self.since = None             # standing at the sign since
    self.go_since = None

  def _event(self, what: str, **kw):
    if self._log is not None:
      try:
        self._log("starview.sign_go", what=what, **kw)
      except Exception:
        pass

  def step(self, policy, frame, model_accel: float):
    held = frame.standstill and (policy.waypoint_holding or policy.standstill_reason == "sign")
    now = frame.model_ns
    if not held or frame.always_hold or (self.since is not None and now < self.since):
      self.since = self.go_since = None
      return frame
    if self.since is None:
      self.since = now
      self._event("hold")
    stood = round((now - self.since) / 1e9, 1)
    if frame.pedal_override or frame.resume_requested:
      self._event("driver", stood=stood)
      self.since = self.go_since = None
      return frame
    wants = (frame.perception_available and not frame.model_should_stop and model_accel >= GO_ACCEL and
             frame.horizon_m is not None and frame.horizon_m >= REACH_M)
    if not wants:
      self.go_since = None
      return frame
    if self.go_since is None:
      self.go_since = now
    if now - self.since < STAND_NS or now - self.go_since < GO_NS:
      return frame
    self._event("go", stood=stood)
    self.since = self.go_since = None
    return replace(frame, pedal_override=True)


def through(owner, cp, frame, model_accel: float):
  """enhanced_stop_runtime.py's hook: the frame its policy gets."""
  if not supported(cp):
    return frame
  own = getattr(owner, "starview_sign_go", None)
  if own is None:
    from openpilot.common.swaglog import cloudlog
    own = owner.starview_sign_go = SignGo(cloudlog.event)
  return own.step(owner.policy, frame, model_accel)
