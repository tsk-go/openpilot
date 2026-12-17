"""Start the route's turn when pulling away (patch 106, Dec 16; owner's bookmark: a left turn from a red light that
openpilot didn't finish - "Why didn't it finish the turn").

Upstream's TurnIntent holds a route turn back while the planner wants to stop (`stop_hold`: set by the model's or the
planner's shouldStop while the blinker is on and the van moves, cleared only at a standstill), so the turn doesn't
start while rolling up to a stop line. But both shouldStop flags lag the standstill by a moment: on the owner's drive
the van left the red light at 18:45:41.38 and the model's / the planner's "stop" cleared 0.18 / 0.20 s later. In
that moment the van was already moving, so the latch set - and, never cleared while moving, it held the turn back for
the whole turn: the model began the left turn on its own guess and only got its turn desire 8 s later, a second into
the turn, from patch 105's turn hold (the wheel past 45 degrees). Every route turn started from a stop meets this.
Upstream already handles the same lag on its signal-only turns (`signal_stop_completed`: "A completed stop may
release after its final planner sample clears"); the route turn's latch has no such release.

This is that release for the route turn: when the latch was set within the first second after leaving a standstill
(the stop just left, still in the last samples), it is let go as soon as neither the model nor the planner says stop.
A stop request that lasts past that second is a real stop ahead, and upstream's latch holds the turn while it lasts.

Patch 111 (Dec 17; owner: "there could be a few cars ahead of me ... it's going to take more than 5 seconds to go in
to the intersection"): upstream's latch also sets while rolling in a line of cars (the stopped car ahead is "stop" to
the planner) and stays until a full standstill, so a line that moves on before the van quite stops - or a light that
turns green as it rolls up - held the route's turn back through the corner. Now any latch is let go once neither the
model nor the planner has said stop for a full second while moving; a stop that comes back sets it again. The same for
turns signalled without a route (no destination, no tablet - owner: "this should be a regular thing"): upstream's
signal path has its own latch (`signal_stop_hold`, let go only after a completed stop), released the same way by
`after_signal_latch` (one hook line in signal_desire, after upstream's latch).

Hook in `navigation/intent.py` TurnIntent.select, one line after upstream's latch:
`turn_pullaway.after_latch(self, cs, now_ns, ...)`. Galaxy: Driving controls › Steering & Torque, "Start the turn when
pulling away" (rows / apply hooks in feature_settings_owner, `torque` authority), default On; Off is the file
/data/starview/turn_pullaway_off, looked at at most once a second. Logs `starview.turn_pullaway` when it lets a latch go.
"""
import os
import weakref

KEY = "starview:turn_pullaway"
LABEL = "Start the turn when pulling away"
REASON = ("openpilot holds the route's turn back while it sees a stop ahead (a red light, a stopped car), and kept " +
          "holding it until a full stop - also just after pulling away, and in a line of cars that moved on. This " +
          "lets the turn go right away when you pull away, and a second after the stop ahead clears while rolling. " +
          "A real stop before the turn still holds it back. Takes effect within a second.")
OFF_FILE = "/data/starview/turn_pullaway_off"

WINDOW_NS = 1_000_000_000      # the first second after leaving a standstill
CLEAR_NS = 1_000_000_000       # no stop from the model or the planner this long while moving: the latch goes (patch 111)
GAP_NS = 200_000_000           # calls further apart than this restart the count
CHECK_NS = 1_000_000_000       # the switch file, at most once a second


def switched_on(path: str | None = None) -> bool:
  return not os.path.exists(path or OFF_FILE)


class _State:
  def __init__(self):
    self.on = True
    self.checked_ns = None
    self.stood = False
    self.since = None          # when the van left its last standstill (within the window)
    self.early = False         # the latch came from the stop just left
    self.clear_since = None    # moving with neither stop flag since then (patch 111)
    self.seen_ns = None        # the route path's last call (a gap restarts the count)
    self.signal_clear_since = None
    self.signal_seen_ns = None
    self.released = 0


_states: "weakref.WeakKeyDictionary[object, _State]" = weakref.WeakKeyDictionary()


def _log(**kw):
  try:
    from openpilot.common.swaglog import cloudlog
    cloudlog.event("starview.turn_pullaway", **kw)
  except Exception:
    pass


def state(intent) -> _State:
  st = _states.get(intent)
  if st is None:
    st = _states[intent] = _State()
  return st


def _check_switch(st, now_ns: int) -> None:
  if st.checked_ns is None or not 0 <= now_ns - st.checked_ns < CHECK_NS:
    st.checked_ns = now_ns
    try:
      st.on = switched_on()
    except OSError:
      st.on = True


def _clear_since(since, seen, now_ns: int, stopping: bool):
  """When the stop flags last became clear while moving (None while stopping); restarted after a gap in the calls."""
  if stopping:
    return None
  if since is None or seen is None or not 0 <= now_ns - seen <= GAP_NS or not 0 <= now_ns - since:
    return now_ns
  return since


def after_signal_latch(intent, cs, now_ns: int, stopping: bool) -> None:
  """intent.py's hook in signal_desire, right after upstream's signal latch: a turn signalled without a route, held back
  by a stop ahead while rolling, goes once that stop has been gone a second (patch 111)."""
  try:
    st = state(intent)
    _check_switch(st, now_ns)
    if not st.on or cs.standstill or not (cs.leftBlinker or cs.rightBlinker):
      st.signal_clear_since = st.signal_seen_ns = None
      return
    st.signal_clear_since = _clear_since(st.signal_clear_since, st.signal_seen_ns, now_ns, stopping)
    st.signal_seen_ns = now_ns
    if (intent.signal_stop_hold and st.signal_clear_since is not None and
        now_ns - st.signal_clear_since >= CLEAR_NS):
      intent.signal_stop_hold = False
      st.released += 1
      _log(what="released", why="cleared", path="signal", after_ms=round((now_ns - st.signal_clear_since) / 1e6))
  except (AttributeError, TypeError, ValueError):
    pass


def after_latch(intent, cs, now_ns: int, stopping: bool) -> None:
  """intent.py's hook, right after upstream sets or clears `stop_hold`: lets go of a latch the stop just left set."""
  try:
    st = state(intent)
    _check_switch(st, now_ns)
    if not st.on:
      st.stood, st.since, st.early, st.clear_since = False, None, False, None
      return
    if cs.standstill:
      st.stood, st.since, st.early, st.clear_since = True, None, False, None
      st.seen_ns = now_ns
      return
    if st.stood:
      st.stood, st.since, st.early = False, now_ns, False
    st.clear_since = _clear_since(st.clear_since, st.seen_ns, now_ns, stopping)
    st.seen_ns = now_ns
    if (not stopping and intent.stop_hold and st.clear_since is not None and now_ns - st.clear_since >= CLEAR_NS):
      intent.stop_hold = False                 # the stop ahead has been gone a second while rolling (patch 111)
      st.released += 1
      _log(what="released", why="cleared", after_ms=round((now_ns - st.clear_since) / 1e6))
    if st.since is None:
      return
    within = 0 <= now_ns - st.since <= WINDOW_NS
    if stopping:
      if within:
        st.early = True          # the planner's last samples of the stop just left
      else:
        st.since, st.early = None, False   # still stopping after a second: a real stop ahead, upstream's latch stands
      return
    if st.early and intent.stop_hold:
      intent.stop_hold = False
      st.released += 1
      _log(what="released", why="pulling away", after_ms=round((now_ns - st.since) / 1e6))
    st.early = False
    if not within:
      st.since = None
  except (AttributeError, TypeError, ValueError):
    pass


# --- Galaxy's switch (feature_settings_owner: TORQUE page row, and its apply for KEY) ---

def _capability(owner):
  from openpilot.starpilot.feature_capabilities import lateral_supported
  cp = owner.vehicle_params()
  if cp is None or not lateral_supported(cp):
    return None
  return (str(cp.carFingerprint), str(cp.steerControlType), KEY)


def rows(owner, configurable: bool) -> tuple:
  from openpilot.starpilot.ui.feature_settings_state import FeatureRow
  capability = _capability(owner)
  if capability is None:
    return ()
  try:
    on = switched_on()
  except OSError:
    on = True
  return (FeatureRow(KEY, LABEL, "On" if on else "Off", b"1" if on else b"0", ("Off", "On"),
                     available=bool(configurable and owner.authority("torque")), default_value="On",
                     vehicle_fingerprint=owner.vehicle_fingerprint(), capability=capability,
                     reason=REASON if configurable else "Unavailable with the current vehicle or feature settings"),)


def apply(owner, request) -> bool:
  current = rows(owner, owner.authority("preferences"))
  if (not current or request.key != KEY or request.value not in ("Off", "On") or not current[0].available or
      request.expected != current[0].source or request.vehicle_fingerprint != owner.vehicle_fingerprint() or
      request.capability != current[0].capability or request.related_source is not None or request.dependencies or
      request.display_unit or request.direction):
    return False
  try:
    if request.value == "On":
      if os.path.exists(OFF_FILE):
        os.unlink(OFF_FILE)
    else:
      os.makedirs(os.path.dirname(OFF_FILE), exist_ok=True)
      with open(OFF_FILE + ".tmp", "w") as f:
        f.write("off\n")
      os.replace(OFF_FILE + ".tmp", OFF_FILE)
  except OSError:
    return False
  return switched_on() == (request.value == "On")
