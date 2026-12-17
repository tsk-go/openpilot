"""Keep turning through a stop (patch 105, Dec 16; owner's bookmark: "In the middle of a turn ... I have to slow down
and stop. If it takes more than a few seconds I guess the model forgets what he's doing. And he's not turning anymore
and it's straightening out the wheel").

The driving model is told about a turn by one pulse: modeld feeds it the desire only on its rising edge ("the model
decides when the action is completed"), and the model keeps that pulse in its desire history - about 5 s (the catalog
models' 25 samples x frame skip 4 at 20 Hz). Upstream's TurnIntent gives the turn desire only while moving: it drops it
once the planner wants to stop (its stop latch, until a full stop) and at a standstill, and gives it again on pulling
away if the blinker is still on. So a stop in the middle of a turn longer than ~5 s - someone crossing the street being
turned into - leaves the model with no turn in its memory, and creeping or pulling away it steers for straight ahead:
the wheel unwinds in the middle of the turn. (Under 0.3 m/s modeld holds the last curve, so it is the creep and the
pull-away where it shows.) Upstream already re-pulses a held turn for its Chronos models (ChronosModelState.run,
`turn_repulse`: one frame without the desire every desire-history length - 2 frames); the catalog models it ships don't.

What this does, on the 4th-gen Sienna (where turn_curve.py acts too), modeld only:
- Hold: once a turn desire went out with the blinker on that side, while that blinker stays on and the wheel is still
  turned toward the turn (from 45 degrees, kept down to 20), the turn desire stays on through slowing, stopping and
  creeping - also where upstream's stop latch or standstill drops it. A stop before the turn (a red light, the wheel
  straight) holds nothing: upstream's latch keeps the turn from starting early, as before. Ends with the blinker
  (either side), the tablet's "lane" / "exit" hold, 20 mph, leaving drive or after 60 s held (until the next turn
  desire); pauses while the wheel is back under 20 degrees or steering is off while moving.
- Reminder: only while the van is stopped or creeping (under 1.5 m/s) with the wheel still turned toward the turn and a
  turn desire on (held or upstream's): one frame without it before the pulse would leave the history (history length -
  2 frames, upstream's Chronos rule), so the next frame is a fresh pulse; and one more as the van starts moving again
  (unless the last pulse is under 1 s old), so it pulls away with the whole history ahead. Never while driving through
  a turn (patch 107, Dec 16 evening, owner's bookmark: a reminder in the last seconds of an ordinary turn kept "turn
  right" in the model's memory about 2 s past the turn's end, as it steered toward a van parked at the curb). Models
  that remind themselves (Chronos) are left alone.

Galaxy's switch "Keep turning through a stop" (Driving controls, under "Full curve in slow turns"), default On. Off is
the file /data/starview/turn_hold_off, looked at once a second. Hooks in modeld.py: the import, `TurnHold(CP)` beside
TurnCurve, `turn_hold.update(...)` right after StarView's after_turn (so turn_curve gets the held turn too), and
`turn_hold.remind(vec_desire)` right after the model's desire vector is made.
"""
import math
import os
import threading

from openpilot.cereal import log
from openpilot.starpilot.system.starview import turn_curve

KEY = "starview:turn_hold"
LABEL = "Keep turning through a stop"
REASON = ("The driving model is told about a turn once and remembers it about 5 seconds. When the van stops in the " +
          "middle of a turn (someone crossing), this keeps the turn on and reminds the model, so it doesn't straighten " +
          "the wheel when you creep or pull away. A stop before the turn is unchanged. Takes effect within a second.")
OFF_FILE = "/data/starview/turn_hold_off"

START_DEG = 45.0              # the wheel toward the turn to start holding it
END_DEG = 20.0                # ... and to keep holding it
MAX_SPEED = 20 * 0.44704      # m/s: TurnIntent's signal turns stop at 20 mph
MOVING = 0.3                  # m/s: modeld's MIN_LAT_CONTROL_SPEED (below it the curve is held anyway)
CREEP = 1.5                   # m/s (3.4 mph): stopped or creeping - the only time the model is reminded
FRESH_FRAMES = 20             # pulling away: a new pulse unless the last one is under 1 s old
MAX_HOLD_S = 60.0
DT = 0.05                     # modeld's frame (DT_MDL)
DEFAULT_MEMORY = 100          # frames of desire history: 25 samples x frame skip 4 (5 s)
MIN_MEMORY, MAX_MEMORY = 20, 400
INTERVAL_S = 1.0
NOT_A_TURN = ("lane", "exit")   # lanes.py: the tablet's blinker holds that are never a turn

TURNS = {log.Desire.turnLeft: 1.0, log.Desire.turnRight: -1.0}   # the WHEEL's side (left = +); a curve's is the other


def switched_on(path: str | None = None) -> bool:
  return not os.path.exists(path or OFF_FILE)


def memory_frames(state) -> int | None:
  """How many model frames a desire pulse stays in this model's history; None when the model reminds itself."""
  if hasattr(state, "turn_repulse"):                       # ChronosModelState: upstream's own re-pulse
    return None
  for queues in (getattr(state, "input_queues", None), getattr(state, "state", None)):
    if not isinstance(queues, dict):
      continue
    for name, queue in queues.items():
      shape = getattr(queue, "shape", None)
      if "desire" in name and shape is not None and len(shape) >= 2:
        frames = int(shape[0])
        if MIN_MEMORY <= frames <= MAX_MEMORY:
          return frames
  return DEFAULT_MEMORY


class TurnHold:
  def __init__(self, cp, *, live: bool = True, path: str | None = None, log_event=None):
    self.supported = turn_curve.supported(cp)
    self.path = path or OFF_FILE
    self.on = self.supported and switched_on(self.path)
    self.armed = log.Desire.none     # the turn openpilot started, while its blinker stays on
    self.holding = False
    self.held_s = 0.0
    self.since_pulse = 0             # model frames since the turn's last pulse
    self.prev_out = log.Desire.none
    self.prev_v: float | None = None
    self.gap = False                 # this frame goes to the model without the turn (the next one is a new pulse)
    self.reminders = 0               # (for tests and logs)
    self.holds = 0                   # holds started (for tests and logs)
    self._memory: dict[int, int | None] = {}
    self._log = log_event
    self._stop = threading.Event()
    if self.supported and live:
      threading.Thread(target=self._run, name="turn-hold", daemon=True).start()

  def _run(self):
    while not self._stop.wait(INTERVAL_S):
      try:
        self.on = switched_on(self.path)
      except OSError:
        pass

  def close(self):
    self._stop.set()

  def _event(self, what: str, **kw):
    if self._log is not None:
      try:
        self._log("starview.turn_hold", what=what, **kw)
      except Exception:
        pass

  def _reminder_every(self, models) -> int | None:
    every = None
    for state in models or ():
      key = id(state)
      if key not in self._memory:
        self._memory[key] = memory_frames(state)
      frames = self._memory[key]
      if frames is not None:
        every = frames - 2 if every is None else min(every, frames - 2)
    return every

  def _release(self, why: str):
    if self.holding:
      self._event("end", why=why, held_s=round(self.held_s, 2))
    self.holding = False
    self.held_s = 0.0

  def _disarm(self, why: str):
    self._release(why)
    self.armed = log.Desire.none

  def update(self, desire: int, sm, models=(), lane_why: str | None = None) -> int:
    """modeld's hook, every model frame, on the desire it is about to give the model. Returns that desire: upstream's,
    or the held turn."""
    reminded, self.gap = self.gap, False
    if not (self.supported and self.on):
      self._disarm("off")
      self.prev_out, self.prev_v = log.Desire.none, None
      return desire
    out = desire
    v = wheel = None
    try:
      cs, cc = sm["carState"], sm["carControl"]
      v = float(cs.vEgo)
      wheel = float(cs.steeringAngleDeg)
      ok = bool(cs.canValid and not cs.canTimeout and str(cs.gearShifter) in turn_curve.DRIVE and math.isfinite(v))
      left, right = bool(cs.leftBlinker), bool(cs.rightBlinker)
      if desire in TURNS:
        self._release("upstream")
        side_on = left and not right if desire == log.Desire.turnLeft else right and not left
        self.armed = desire if side_on else log.Desire.none
      elif desire != log.Desire.none:
        self._disarm("other desire")
      elif self.armed != log.Desire.none:
        side = TURNS[self.armed]
        side_on = left and not right if side > 0 else right and not left
        toward = wheel * side
        if not side_on:
          self._disarm("blinker")
        elif lane_why in NOT_A_TURN:
          self._disarm("lane hold")
        elif not ok:
          self._disarm("car")
        elif v >= MAX_SPEED:
          self._disarm("speed")
        elif self.held_s >= MAX_HOLD_S:
          self._disarm("time")
        else:
          turned = toward >= (END_DEG if self.holding else START_DEG)
          steering = bool(cc.latActive) or v < MOVING
          if turned and steering:
            if not self.holding:
              self.holds += 1
              self._event("start", side="left" if side > 0 else "right", wheel=round(toward, 1), v=round(v, 2))
            self.holding = True
            self.held_s += DT
            out = self.armed
          else:
            self._release("wheel" if not turned else "steering")
    except (KeyError, AttributeError, TypeError, ValueError):
      self._disarm("error")
      out = desire
      v = wheel = None
    if out in TURNS:
      self.since_pulse = 0 if (out != self.prev_out or reminded) else self.since_pulse + 1
      self._remind(out, v, wheel, models)
    self.prev_out = out
    self.prev_v = v if v is not None and math.isfinite(v) else None
    return out

  def _remind(self, out: int, v: float | None, wheel: float | None, models) -> None:
    """Whether this frame goes to the model without the turn: only stopped or creeping in the middle of the turn."""
    if v is None or wheel is None or not (math.isfinite(v) and math.isfinite(wheel)):
      return
    if wheel * TURNS[out] < END_DEG:
      return
    every = self._reminder_every(models)
    if not every or every <= 0:
      return
    pulling_away = self.prev_v is not None and self.prev_v < MOVING <= v
    due = v < CREEP and self.since_pulse >= every - 1      # the next frame's pulse comes `every` after the last one
    if due or (pulling_away and self.since_pulse >= FRESH_FRAMES):
      self.gap = True
      self.reminders += 1
      self._event("remind", side="left" if TURNS[out] > 0 else "right", v=round(v, 2),
                  why="pulling away" if pulling_away and not due else "stopped")

  def remind(self, vec_desire) -> None:
    """modeld's hook on the model's desire vector: on a reminder frame the turn is left out, so the next frame is a
    fresh pulse."""
    if self.gap:
      vec_desire[log.Desire.turnLeft] = 0
      vec_desire[log.Desire.turnRight] = 0


# --- Galaxy's switch (feature_settings_owner: TORQUE page row, and its apply for KEY) ---

def _capability(owner):
  from openpilot.starpilot.feature_capabilities import lateral_supported   # steering at all (the SecOC key, safety)
  cp = owner.vehicle_params()
  if cp is None or not turn_curve.supported(cp) or not lateral_supported(cp):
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
