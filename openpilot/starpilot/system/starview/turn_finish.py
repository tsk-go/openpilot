"""Finish turns (patch 109, Dec 16; owner's bookmark, a left turn from a red light: "Why didn't it finish the turn";
part 2 of the fix, the owner: "build it but it should be default off").

In that turn the driving model began straightening the wheel 52 degrees into a 90-degree corner (225 -> 105 degrees of
wheel in half a second, its own curve, with its turn desire on and the torque fine) and the owner finished the turn.
The model doesn't know the corner's angle; the route does. So on the 4th-gen Sienna, in a turn of the route that openpilot
is making, this keeps the curve the van was turning on until the van points down the new street:

- The corner's angle comes from the route's line (navigation side, `route_turn`, hooked after upstream's progress in
  navigation/runtime.py): the route's direction 10 - 40 m before the maneuver against 10 - 40 m after it, for the
  instruction's maneuver, written to /dev/shm/starview_route_turn.json (only while the switch is on). Only left / right
  / sharp turns of 45 - 165 degrees on the side of the turn desire, the maneuver within 150 m.
- modeld (`TurnFinish.update`; since patch 115 on the message modeld sends, after upstream's creep-turn correction): from the turn desire on, how far the van
  has turned comes from controlsd's curvature (from the wheel) x speed. Once it has turned 20 degrees, the curve it was
  following (its largest, smoothed over 0.3 s) is a floor for the model's curve toward the turn - the model may ask
  for more, never less - in full until 15 degrees before the corner's angle, then fading out by 5 degrees before it,
  where the model's own straightening finishes the turn.
- Ends at once when the driver steers (held 0.25 s since patch 115; the brake ended it too before that), steering
  goes off, the gear leaves drive, another desire comes (a lane
  change), above 20 mph, or the turn is done; fades out over 0.5 s after 12 s of turning; nothing happens when the van
  doesn't turn (no 20 degrees within 2 s of the desire ending).
- It starts counting only with the wheel within 30 degrees of straight, so a stop and a new turn desire in the middle
  of a turn never start the count again from zero; and not within 5 s after a turn it followed.
- Turns without a route (patch 114, Dec 17; the owner's drive that day: a right turn behind a car whose wheel the model
  unwound at about 110 degrees, and a 120-degree left asked for a quarter of its curve; "Yes" to extending this to
  turns he signals himself): when no fresh route turn on the desire's side is there - no route, or the driver turning
  somewhere else - the corner is taken as SIGNAL_ANGLE (85 degrees: most street corners; held in full to 70, gone by 80,
  the model finishes the rest). Logged with source "route" / "signal".
- Never with the switch off.

Patch 115 (Dec 17 evening; the owner's 19:01 left turn from a red light, him on the pedals, Always On Lateral steering:
"It gave up two times in the middle of a turn"; "anything that can make it work ... it shouldn't be related to the
tablet"). Three things held it back, and one runs through every logged turn:
- The model's own plan (where it means the van to go, modelV2.position) turned much tighter than its steering ask: at the
  first give-up the plan's curve was 0.115 / m and the ask 0.028, at the second 0.147 and 0.086; the same in that
  day's 12:31 and 12:34 turns (0.109 against 0.042, 0.118 against 0.027). So the floor now also follows the plan: the
  curve of the plan's path 1.3 s ahead (4 - 14 m, and 3 m beyond it, both bending the same way - upstream's
  `_plan_dual_probe`, as its Ioniq 6 turn lead uses it) x 0.85, at most 0.15 / m, smoothed over 0.2 s, while the
  turn desire is on and through the turn; it ends by itself as the plan straightens out of the corner, so a corner
  sharper than the assumed angle is still followed to its end. Only from a plan reaching 7 m ahead, only toward the
  turn, and not before the turn begins while the model steers the other way.
- It ended at once when the brake was pressed - the owner brakes into turns - and on the steering's one-frame "pressed"
  readings while the wheel spins fast (four in that turn, 20 ms each). Now the brake doesn't end it, and the driver's
  steering ends it only when held a quarter of a second (`PRESS_S`).
- The first give-up came with the wheel at 110 degrees but the van barely turned (1 degree at 2.6 mph): the floor of
  the curve followed now begins at 20 degrees turned or with the wheel 90 degrees toward the turn.
And it is applied to the message modeld sends, after upstream's creep-turn correction, instead of the model's own
action: the model's prev_action input stays its own (upstream's own turn helpers never feed back either).

openpilot's curvature is positive to the right (turn_curve.SIDES). Galaxy's switch "Finish turns" (was "Finish route turns") (Driving
controls, under "Start the turn when pulling away"), default OFF: On is the file /data/starview/turn_finish_on, looked
at once a second. Logs `starview.turn_finish` start / hold / end in the rlog.
"""
import json
import math
import os
import threading
import time
from bisect import bisect_right

from openpilot.cereal import log
from openpilot.starpilot.lateral.model_turn_assist import _plan_dual_probe, get_plan_reach
from openpilot.starpilot.system.starview import turn_curve

KEY = "starview:turn_finish"
LABEL = "Finish turns"
REASON = ("In a turn openpilot is making, steers at least most of the curve of the path the driving model itself plans " +
          "(it often asks for less), and keeps the curve until the van points down the new street: on your route to the " +
          "corner's own angle, in a turn you signal yourself to about 85 degrees or as far as the plan still turns. " +
          "Braking doesn't stop it; holding the wheel does. Takes effect within a second.")
ON_FILE = "/data/starview/turn_finish_on"
ROUTE_FILE = "/dev/shm/starview_route_turn.json"

DT = 0.05                     # modeld's frame
INTERVAL_S = 1.0
ROUTE_FRESH_NS = 3_000_000_000
ROUTE_MAX_M = 150.0           # the maneuver this close when the turn desire comes
ROUTE_READ_NS = 500_000_000   # while waiting for a route angle: read at most twice a second
WRITE_NS = 200_000_000        # navigation side: at most 5 writes a second
MIN_ANGLE, MAX_ANGLE = 45.0, 165.0
SIGNAL_ANGLE = 85.0           # a turn without a route turn on its side: most street corners (patch 114)
NEAR_M, FAR_M = 10.0, 40.0    # the route's direction this far before / after the maneuver
TURN_MODIFIERS = ("left", "right", "sharpLeft", "sharpRight")
START_DEG = 20.0              # turned this far: the floor begins
HOLD_TO_DEG = 15.0            # in full until this far from the corner's angle
DONE_DEG = 5.0                # ... fading out by this far from it: done
MIN_CURVE = 0.02              # 1/m (a 50 m radius): smaller is no street corner
MAX_CURVE = 0.25
SMOOTH_S = 0.3
MAX_TURNING_S = 12.0
FADE_S = 0.5
NO_TURN_S = 2.0
ARM_WHEEL_DEG = 30.0          # it starts counting only with the wheel near straight (never in the middle of a turn)
AFTER_TURN_NS = 5_000_000_000 # after a turn it held or finished: no new start for 5 s
MAX_SPEED = 20 * 0.44704
MIN_SPEED = 0.3               # m/s: modeld's MIN_LAT_CONTROL_SPEED (below it modeld holds the last curve)
PRESS_S = 0.25                # the driver's steering ends it only when held this long (patch 115)
WHEEL_START_DEG = 90.0        # ... or the wheel this far toward the turn: the floor begins (patch 115)
PLAN_NEAR_T, PLAN_NEAR_MIN, PLAN_NEAR_MAX, PLAN_FAR_EXTRA = 1.3, 4.0, 14.0, 3.0   # upstream's turn lead probe
PLAN_SCALE = 0.85             # upstream's TURN_LEAD_SCALE
PLAN_CAP = 0.15               # 1/m (a 6.7 m radius; the Sienna's full lock is ~0.2)
PLAN_REACH_MIN = 7.0          # upstream's CURVATURE_HOLD_REACH_MIN
PLAN_SMOOTH_S = 0.2
MODEL_OPPOSE = 0.003          # upstream's TURN_LEAD_MODEL_OPPOSE
MAX_TURN_DEG = 180.0
DRIVE = turn_curve.DRIVE
SIDES = turn_curve.SIDES      # the sign of a curve toward the turn: left -1, right +1


def switched_on(path: str | None = None) -> bool:
  return os.path.exists(path or ON_FILE)


# --- the navigation side: the corner's angle from the route ---

def _point_at(points, cumulative, along: float):
  along = min(max(along, 0.0), cumulative[-1])
  i = min(max(bisect_right(cumulative, along) - 1, 0), len(points) - 2)
  span = cumulative[i + 1] - cumulative[i]
  f = (along - cumulative[i]) / span if span > 1e-6 else 0.0
  (x1, y1), (x2, y2) = points[i], points[i + 1]
  return x1 + f * (x2 - x1), y1 + f * (y2 - y1)


def _bearing(a, b) -> float:
  """Compass degrees from a to b ((lon, lat) points, a few tens of metres apart)."""
  x = (b[0] - a[0]) * math.cos(math.radians((a[1] + b[1]) / 2))
  y = b[1] - a[1]
  return math.degrees(math.atan2(x, y))


def corner_angle(points, cumulative, along: float) -> float | None:
  """The route's turn at `along` metres of its line, in degrees: right positive. None too near either end."""
  if len(points) < 2 or along - FAR_M < 0 or along + FAR_M > cumulative[-1]:
    return None
  before = _bearing(_point_at(points, cumulative, along - FAR_M), _point_at(points, cumulative, along - NEAR_M))
  after = _bearing(_point_at(points, cumulative, along + NEAR_M), _point_at(points, cumulative, along + FAR_M))
  return (after - before + 180.0) % 360.0 - 180.0


class _Writer:
  def __init__(self):
    self.key = None
    self.angle = None
    self.written = 0


_writer = _Writer()


def route_turn(route, progress, now_ns: int, *, path: str | None = None, on_path: str | None = None) -> None:
  """navigation/runtime.py's hook after upstream's progress: the instruction's maneuver and its angle for modeld."""
  try:
    if not switched_on(on_path) or route is None or progress is None:
      return
    if now_ns - _writer.written < WRITE_NS:
      return
    instruction = progress.instruction
    steps_end = float(route.steps[-1].end)
    line_end = float(route.cumulative[-1])
    distance = float(instruction["distanceMeters"])
    remaining = float(instruction["remainingDistanceMeters"])
    along = (steps_end - remaining + distance) * line_end / max(steps_end, 1.0)   # step metres -> the line's metres
    key = (id(route), round(along))
    if key != _writer.key:
      _writer.key, _writer.angle = key, corner_angle(route.points, route.cumulative, along)
    value = {"t": int(now_ns), "dist": round(distance, 1), "angle": None if _writer.angle is None else round(_writer.angle, 1),
             "type": str(instruction.get("maneuverType", "")), "mod": str(instruction.get("maneuverModifier", ""))}
    target = path or ROUTE_FILE
    with open(target + ".tmp", "w") as f:
      json.dump(value, f)
    os.replace(target + ".tmp", target)
    _writer.written = now_ns
  except (OSError, KeyError, IndexError, TypeError, ValueError, AttributeError, ZeroDivisionError):
    pass


def read_route_turn(now_ns: int, path: str | None = None):
  """(angle, distance) of the route's next maneuver if it is a fresh, usable turn; else None."""
  try:
    with open(path or ROUTE_FILE) as f:
      value = json.load(f)
    angle, dist, stamp = value["angle"], float(value["dist"]), int(value["t"])
    if (angle is None or not 0 <= now_ns - stamp <= ROUTE_FRESH_NS or value.get("mod") not in TURN_MODIFIERS or
        not 0 <= dist <= ROUTE_MAX_M):
      return None
    angle = float(angle)
    if not (math.isfinite(angle) and MIN_ANGLE <= abs(angle) <= MAX_ANGLE):
      return None
    return angle, dist
  except (OSError, ValueError, KeyError, TypeError):
    return None


# --- modeld's side ---

class TurnFinish:
  def __init__(self, cp, *, live: bool = True, on_path: str | None = None, route_path: str | None = None,
               log_event=None, clock=time.monotonic_ns):
    self.supported = turn_curve.supported(cp)
    self.on_path = on_path or ON_FILE
    self.route_path = route_path or ROUTE_FILE
    self.on = self.supported and switched_on(self.on_path)
    self._clock = clock
    self._log = log_event
    self._read_at = 0
    self._quiet_until = 0
    self._reset()
    self.lifts = 0                    # frames the floor raised the model's curve (for tests and logs)
    self.last_floor = 0.0
    self._stop = threading.Event()
    if self.supported and live:
      threading.Thread(target=self._run, name="turn-finish", daemon=True).start()

  def _reset(self):
    self.side = 0.0                   # the curve's sign toward the turn; 0 = not armed
    self.desire = log.Desire.none
    self.target = 0.0                 # the corner's angle, degrees
    self.heading = 0.0                # turned so far, degrees toward the turn
    self.smooth = 0.0
    self.peak = 0.0
    self.turning_s = 0.0
    self.no_desire_s = 0.0
    self.fade = 1.0
    self.fading = False
    self.holding = False
    self.press_s = 0.0
    self.begun = False
    self.plan = 0.0                   # the plan's curve toward the turn, smoothed
    self._last_ns = None

  def _run(self):
    while not self._stop.wait(INTERVAL_S):
      try:
        self.on = switched_on(self.on_path)
      except OSError:
        pass

  def close(self):
    self._stop.set()

  def _event(self, what: str, **kw):
    if self._log is not None:
      try:
        self._log("starview.turn_finish", what=what, **kw)
      except Exception:
        pass

  def _end(self, why: str):
    if self.side:
      self._event("end", why=why, heading=round(self.heading, 1), target=round(self.target, 1),
                  turning_s=round(self.turning_s, 2))
      if self.heading >= START_DEG:
        self._quiet_until = self._clock() + AFTER_TURN_NS
    self._reset()

  def _arm(self, desire: int, now_ns: int, wheel: float):
    if now_ns < self._quiet_until or not abs(wheel) < ARM_WHEEL_DEG or now_ns - self._read_at < ROUTE_READ_NS:
      return
    self._read_at = now_ns
    turn = read_route_turn(now_ns, self.route_path)
    route = turn is not None and turn[0] * SIDES[desire] > 0
    self._reset()
    self.side, self.desire = SIDES[desire], desire
    self.target = abs(turn[0]) if route else SIGNAL_ANGLE
    self._last_ns = now_ns
    self._event("start", side="left" if self.side < 0 else "right", target=round(self.target, 1),
                source="route" if route else "signal", dist=round(turn[1], 1) if route else None)

  def _plan_curve(self, model, v: float) -> float:
    """The plan's curve toward the turn (upstream's dual probe 1.3 s ahead), 0 when it bends the other way or is short."""
    try:
      if get_plan_reach(model) < PLAN_REACH_MIN:
        return 0.0
      near = min(max(PLAN_NEAR_T * v, PLAN_NEAR_MIN), PLAN_NEAR_MAX)
      k = float(_plan_dual_probe(model, near, near + PLAN_FAR_EXTRA)) * self.side
      return k if math.isfinite(k) and k > 0.0 else 0.0
    except (AttributeError, TypeError, ValueError, IndexError, OverflowError):
      return 0.0

  def update(self, model, v_ego: float, desire: int, sm) -> None:
    """modeld's hook, every model frame, on the modelV2 message it is about to send (after upstream's creep-turn
    correction): its action's curve toward the turn is raised to the floor, never lowered."""
    self.last_floor = 0.0
    if not (self.supported and self.on):
      if self.side:
        self._end("off")
      return
    now = self._clock()
    try:
      action = model.action
      cs, cc, ctl = sm["carState"], sm["carControl"], sm["controlsState"]
      if self.side and desire in SIDES and SIDES[desire] != self.side:
        self._end("other turn")
      if not self.side and desire in SIDES:
        self._arm(desire, now, float(cs.steeringAngleDeg))
      if not self.side:
        return
      v = float(v_ego)
      dt = min(max((now - self._last_ns) / 1e9, 0.0), 0.2) if self._last_ns is not None else DT
      self._last_ns = now
      self.press_s = self.press_s + dt if cs.steeringPressed else 0.0
      if self.press_s >= PRESS_S:
        return self._end("driver steering")
      if not (cc.latActive and cs.canValid and not cs.canTimeout and str(cs.gearShifter) in DRIVE):
        return self._end("steering off")
      if desire not in SIDES and desire != log.Desire.none:
        return self._end("other desire")
      if v > MAX_SPEED:
        return self._end("speed")
      toward = float(ctl.curvature) * self.side
      wheel = -float(cs.steeringAngleDeg) * self.side      # the wheel toward the turn (the wheel's left is +)
      if not (math.isfinite(toward) and math.isfinite(v) and math.isfinite(wheel)):
        return self._end("data")
      self.heading += math.degrees(toward * v * dt)
      a = min(dt / SMOOTH_S, 1.0)
      self.smooth += a * (toward - self.smooth)
      plan = self._plan_curve(model, v) if (desire in SIDES or self.begun) else 0.0
      self.plan += min(dt / PLAN_SMOOTH_S, 1.0) * (plan - self.plan)
      if not self.begun:
        if self.heading >= START_DEG or wheel >= WHEEL_START_DEG:
          self.begun = True
        else:
          self.no_desire_s = 0.0 if desire in SIDES else self.no_desire_s + dt
          if self.no_desire_s >= NO_TURN_S:
            return self._end("no turn")
      if self.heading >= MAX_TURN_DEG:
        return self._end("done")
      if self.begun:
        self.turning_s += dt
        self.peak = min(max(self.peak, self.smooth), MAX_CURVE)
        if self.turning_s >= MAX_TURNING_S and not self.fading:
          self.fading = True
      if self.fading:
        self.fade -= dt / FADE_S
        if self.fade <= 0.0:
          return self._end("time")
      model_k = float(action.desiredCurvature) * self.side
      if not math.isfinite(model_k):
        return
      remaining = self.target - self.heading
      peak_floor = 0.0
      if self.begun and self.peak >= MIN_CURVE and remaining > DONE_DEG:
        peak_floor = self.peak * min(1.0, (remaining - DONE_DEG) / (HOLD_TO_DEG - DONE_DEG))
      plan_floor = min(PLAN_SCALE * self.plan, PLAN_CAP) if v >= MIN_SPEED else 0.0
      if not self.begun and model_k < -MODEL_OPPOSE:
        plan_floor = 0.0                                  # the model steering the other way before the turn: its call
      if self.begun and remaining <= DONE_DEG and plan_floor <= max(model_k, 0.0):
        return self._end("done")                          # the corner's angle reached and the plan asks no more
      floor = max(peak_floor, plan_floor) * self.fade
      if floor > 0.0 and model_k < floor:
        if not self.holding:
          self.holding = True
          self._event("hold", heading=round(self.heading, 1), model=round(model_k, 4), floor=round(floor, 4),
                      source="plan" if plan_floor >= peak_floor else "peak", v=round(v, 2))
        self.lifts += 1
        self.last_floor = floor
        action.desiredCurvature = float(self.side * floor)
    except (KeyError, AttributeError, TypeError, ValueError):
      self._end("error")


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
    on = False
  return (FeatureRow(KEY, LABEL, "On" if on else "Off", b"1" if on else b"0", ("Off", "On"),
                     available=bool(configurable and owner.authority("torque")), default_value="Off",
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
    if request.value == "Off":
      if os.path.exists(ON_FILE):
        os.unlink(ON_FILE)
    else:
      os.makedirs(os.path.dirname(ON_FILE), exist_ok=True)
      with open(ON_FILE + ".tmp", "w") as f:
        f.write("on\n")
      os.replace(ON_FILE + ".tmp", ON_FILE)
  except OSError:
    return False
  return switched_on() == (request.value == "On")
