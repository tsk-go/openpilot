"""Stop first, then turn (patch 138, Dec 29; the owner at a red light before a left turn: "It never passed a red light on
its own. It must be something in the code you changed").

What the log of that approach shows. At 8 mph, 30 m before the corner, the driving model planned to stop 11 m ahead (its
plan ended at 0.9 mph) and Enhanced Stops was braking for the same light. Then the tablet's blinker came on for the turn,
upstream's TurnIntent gave the model "turn left", and 0.2 s later the model's plan went on through the intersection at 13
mph; the van rolled into the red light at 6 mph until the owner braked. The model takes a turn desire as "go and turn": in
his logs since Dec 17 it dropped its stop within a second 6 of the 7 times it got one while it planned to stop (he was on
the brake himself in most of them). Upstream holds the turn back only while shouldStop is set (the last moment of a stop),
and on its path for turns without a route while the planner's speeds end in a crawl.

So, with openpilot on the pedals, the turn is held back:
- while the model's own plan stops before the corner: slower than 1 m/s at least `BEFORE_CORNER_M` 6 m before the route's
  corner (without a route within `NO_ROUTE_M` 25 m). A stop at the end of a road that only turns is at the corner itself,
  so it doesn't count.
- while Enhanced Stops brings the van to a stop (a red light, a stop sign): its episode in starpilotLongitudinalPlan.
In 31 logged turns this holds back exactly the ones with a stop before them, and not for one frame a turn without one.
It uses upstream's own latches (`stop_hold`, `signal_stop_hold`): after the full stop upstream gives the turn as the van
pulls away; when the light turns green while still rolling, turn_pullaway does a second later. A turn already under way
(the wheel 45 degrees in) is left alone, and with the driver on the pedals or his foot on the gas nothing is held back
(a right turn on red is his to make).

Always on, no switch: it only ever waits. 4th-gen Sienna. Hooks: modeld.py makes it (`navigation_turn.starview_stop`) and
shows it each plan (`saw`); navigation/intent.py's two turn_pullaway lines go through `route` / `signal`. Logs
`starview.stop_first` hold / go.
"""
import math

from openpilot.starpilot.system.starview import turn_curve

SLOW = 1.0                      # m/s: slower than this in the plan is a stop
CREEP = 0.5
BEFORE_CORNER_M = 6.0
FARTHEST_M = 30.0
NO_ROUTE_M = 25.0
KEEP_NS = 300_000_000           # one odd frame doesn't let go
ENHANCED_FRESH_NS = 250_000_000
TURNING_DEG = 45.0              # the wheel this far toward the turn: it is under way


def planned_stop(model) -> float | None:
  """Metres to the first near-stop in the model's own plan; None when it plans none."""
  try:
    x, v = model.position.x, model.velocity.x
    if len(x) < 5 or len(x) != len(v):
      return None
    if v[0] < CREEP and v[-1] > SLOW:         # pulling away
      return None
    slow = min(SLOW, max(0.5 * v[0], 0.2))
    for i in range(4, len(v)):                # from 0.16 s on
      if v[i] < slow:
        ahead = float(x[i] - x[0])
        return max(ahead, 0.0) if math.isfinite(ahead) else None
  except (AttributeError, TypeError, ValueError, IndexError):
    pass
  return None


class EnhancedStops:
  """Is Enhanced Stops bringing the van to a stop right now (starpilotLongitudinalPlan, sent by the planner)?"""
  def __init__(self):
    self._sock = None
    self._episode, self._stamp = 0, 0

  def active(self, now_ns: int) -> bool:
    from openpilot.cereal import messaging
    if self._sock is None:
      self._sock = messaging.sub_sock("starpilotLongitudinalPlan", conflate=True)
    m = messaging.recv_one_or_none(self._sock)
    if m is not None:
      self._episode, self._stamp = int(m.starpilotLongitudinalPlan.forceStopEpisodeMonoTime), int(m.logMonoTime)
    return self._episode > 0 and 0 <= now_ns - self._stamp <= ENHANCED_FRESH_NS


class StopFirst:
  def __init__(self, cp, *, log_event=None, enhanced=None):
    self.supported = bool(turn_curve.supported(cp) and cp.openpilotLongitudinalControl)
    self._log = log_event
    self._enhanced = enhanced or EnhancedStops()
    self.plan_m = None            # the model's newest plan stops this far ahead
    self._until = {}              # each path's (route / signal) own: both may be asked in one frame
    self.holding = {}

  def saw(self, model) -> None:
    """modeld's hook: the plan it is about to send."""
    if self.supported:
      self.plan_m = planned_stop(model)

  def _event(self, what: str, **kw):
    if self._log is not None:
      try:
        self._log("starview.stop_first", what=what, **kw)
      except Exception:
        pass

  def _why(self, now_ns: int, corner_m: float | None) -> str:
    far = NO_ROUTE_M if corner_m is None else min(corner_m - BEFORE_CORNER_M, FARTHEST_M)
    if self.plan_m is not None and self.plan_m <= far:
      return "model"
    enhanced = self._enhanced.active(now_ns)
    return "enhanced stop" if enhanced and (corner_m is None or corner_m > BEFORE_CORNER_M) else ""

  def ahead(self, path: str, sm, now_ns: int, corner_m: float | None) -> bool:
    """Is there a stop to make before the turn that is signalled?"""
    cs = sm["carState"]
    wheel = float(cs.steeringAngleDeg) * (1.0 if cs.leftBlinker else -1.0)       # toward the turn (the wheel's left is +)
    if (not self.supported or cs.leftBlinker == cs.rightBlinker or cs.standstill or cs.gasPressed or cs.brakePressed or
        not sm["carControl"].longActive or not wheel < TURNING_DEG):
      self._until[path], self.holding[path] = 0, False
      return False
    why = self._why(now_ns, corner_m)
    if why:
      self._until[path] = now_ns + KEEP_NS
    holding = now_ns < self._until.get(path, 0)
    if holding != self.holding.get(path, False):
      self._event("hold" if holding else "go", path=path, why=why, v=round(float(cs.vEgo), 2), corner_m=None if corner_m is None else round(corner_m, 1),
                  plan_m=None if self.plan_m is None else round(self.plan_m, 1))
      self.holding[path] = holding
    return holding


def _ahead(intent, path: str, sm, now_ns: int, corner_m: float | None) -> bool:
  own = getattr(intent, "starview_stop", None)        # none in upstream's own tests
  try:
    return own is not None and own.ahead(path, sm, now_ns, corner_m)
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


def route(intent, sm, now_ns: int, nav, stopping: bool) -> bool:
  """TurnIntent.select's hook after upstream's latch: sets it for a stop before the route's corner. Returns whether there
  is a stop ahead, upstream's flags included (turn_pullaway lets go by it)."""
  from openpilot.starpilot.navigation.intent import instruction_distance
  try:
    corner = float(instruction_distance(nav, nav.instruction, sm["carState"].vEgo, now_ns, advance=True))
  except (AttributeError, KeyError, TypeError, ValueError):
    return stopping
  if not math.isfinite(corner) or not _ahead(intent, "route", sm, now_ns, corner):
    return stopping
  intent.stop_hold = True
  return True


def signal(intent, sm, now_ns: int, stopping: bool) -> bool:
  """The same in signal_desire, for a turn signalled without a route (or not the route's)."""
  if not _ahead(intent, "signal", sm, now_ns, None):
    return stopping
  intent.signal_stop_hold = True
  return True
