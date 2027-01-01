"""Experimental Navigation and our own turn helpers (patch 142, Dec 29; by the destination since patch 147, Dec 30).

Upstream's Experimental Navigation (NavAutoDrive, off by default) drives the route's turns itself: a driving model that is
given the route's map (or, without one, its own turn requests, reminder, stop hold and turn speeds). Our helpers were made
for models that only get "turn left / right": Full curve in slow turns, Keep turning through a stop, Finish turns, Start
turns sooner, Slower, sooner turns, and Stop first, then turn. Two of them on one turn would add up, so with Experimental
Navigation on and a destination set they rest, whatever their switches say. Of Slower, sooner turns only the way in rests
(`way_in`): not speeding up again in the middle of a turn adds to nothing (patch 152).

Without a destination it drives no turn: since upstream's cc196c8fb1 the driver's blinker asks the model for one again, as
with Experimental Navigation off, so the helpers work again then too. `TurnHelpers.update`, every frame: they work while
upstream's own `navigation_idle` says there is no destination (a route that is loading, lost or old is not that), and they
only ever change over a second after it changed and with no turn under way: no blinker and the wheel within `STRAIGHT_DEG`
for 3 s, so none of them is left in the middle of something. With Experimental Navigation off nothing here does anything.

What fixes the route itself (the RTK fix, a turn behind the car, a red light before the last turn) and the steering force
stay on in both. Both processes read upstream's switch once as they start (modeld's TurnIntent.auto_drive, plannerd's
argument), as upstream does: it applies from the next drive. Hooks: modeld.py makes `turn_helpers` after the helpers and
calls its update before the turn is chosen; longitudinal_planner.py the same for TurnSpeed.
"""
import math

from openpilot.starpilot.navigation import intent

NOTE = " Rests while Experimental Navigation is on and a destination is set: that drives the turns itself then."

STRAIGHT_DEG = 20.0
CALM_NS = 3_000_000_000
CHANGED_NS = 1_000_000_000            # a late message is not a new destination


class TurnHelpers:
  def __init__(self, experimental_nav: bool, *helpers, log_event=None):
    self.experimental_nav = bool(experimental_nav)
    self.helpers = tuple(helper for helper in helpers if helper.supported)     # the car's own answer stays
    self._log = log_event
    self._busy_ns = None                  # when a turn was last under way
    self._changed_ns = None               # since when the destination says otherwise
    self.working = not self.experimental_nav
    self._set(self.working)

  def _set(self, working: bool):
    self.working = working
    for helper in self.helpers:
      if hasattr(helper, "way_in"):
        helper.way_in = working
      else:
        helper.supported = working

  def update(self, sm, now_ns: int) -> bool:
    if not self.experimental_nav or not self.helpers:
      return self.working
    try:
      cs = sm["carState"]
      wheel = float(cs.steeringAngleDeg)
      if cs.leftBlinker or cs.rightBlinker or not math.isfinite(wheel) or abs(wheel) > STRAIGHT_DEG:
        self._busy_ns = now_ns
      idle = intent.navigation_idle(sm, now_ns)
    except (KeyError, AttributeError, TypeError, ValueError):
      return self.working                 # no car data: nothing is decided on it
    if idle == self.working:
      self._changed_ns = None
      return self.working
    if self._changed_ns is None:
      self._changed_ns = now_ns
    if now_ns - self._changed_ns >= CHANGED_NS and (self._busy_ns is None or now_ns - self._busy_ns >= CALM_NS):
      self._changed_ns = None
      self._set(idle)
      if self._log is not None:
        try:
          self._log("starview.turn_helpers", working=idle)
        except Exception:
          pass
    return self.working
