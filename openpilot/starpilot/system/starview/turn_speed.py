"""Slower, sooner turns (patch 136, Dec 28; a right turn taken too fast, close to a pole).

What the logs of that turn and the two after it showed:
- Upstream's route slowdown aims at 14 mph for every plain left / right (navigation/intent.py TARGET_MPH; Galaxy's "Turn
  slowdown distance" only moves where the braking starts). The owner himself drives such corners at a median 6.4 mph
  (32 turns in his logs, 5 - 8 in the middle, 7.4 - 8.4 on the way out); openpilot on the pedals did 8 in right turns
  and 10 - 11 in left ones.
- That limit belongs to the route's instruction, and the instruction moves on in the middle of the intersection: 32
  degrees into the 90-degree corner the limit was gone and the van went from 8 to 10 mph at full steering force.
- The van ran 2 - 2.6 m outside the path the model itself had planned (0.5 m in that evening's good turn).

So, 4th-gen Sienna with openpilot on the pedals, only ever slower than upstream's target:
- On the way in to a right turn (`_approach`; until patch 140 to a left one too): upstream's own slowdown (its 14 mph, its
  distance rule, "Turn slowdown distance"), done
  15 m earlier, so it is over when the blinker comes on (~105 ft before the turn); and once the blinker is on for that
  turn, down to 8 mph by 17 m before the corner's middle for a corner of 75 degrees or more (7 from 110), rising to 12 at
  45 degrees; less than that is left to upstream. The angle is the route line's (turn_finish's file); unknown = a normal
  corner. Without the blinker never below upstream's target: the tablet holds the signal back when the van isn't in a
  lane that turns, and 8 mph in a through lane would only be in everybody's way.
- In the turn (`_curve`): with the blinker on (and 2 s after it), below 25 mph, the speed that keeps the sideways push at
  `LAT` 1.2 m/s2 (the owner's own 1.1 - 1.3) on the tightest of what the van turns, what is asked and what the model
  plans 1.3 s ahead; that curve is let go slowly (0.03 / m a second), so the van doesn't speed up while it is still
  turning, and does as the turn opens. 0.11 / m = 7.4 mph, 0.07 = 9.3, 0.04 = 12.3; never below 6 mph.
- Nothing with the gas or the brake pressed, openpilot off the pedals, no fresh data, or the switch off.
It goes in as (part of) upstream's own navigation target, so the planner brakes for it as gently as for upstream's (at
most 1 m/s2) and lets nothing speed the van up past it.

Patch 140 (Dec 29, his first drive with it, 0:14 - 0:36 am). The model starts a turn about 3 s after it gets the turn
desire, wherever the van is by then, so the speed decides where it turns:
- Right turns: one where the van came to the blinker at 14 mph began 10 m before the corner and missed it ("started
  slowing down too late"); one that began 14 m before it ended 2 m on the right side of the new street, as it should. So on
  the way to a right turn it is at `BLINKER_MPH` 12 by the time the blinker comes on.
- Left turns got too tight: at 5 - 8 mph all three ended 0.5 - 1.7 m on the wrong side of the new street's middle ("ended up
  in the wrong side of the road"); one at 11 - 13 mph the evening before ended 0.4 m on the right side. So a left turn is
  left to upstream's 14 mph on the way in, and in it the sideways push may be `LAT_LEFT` 2.0 m/s2 (0.075 / m = 11.5 mph).

Patch 152 (Jan 1; a right turn with a destination set and Experimental Navigation on, where the van went from 6 to 10 mph in
the turn toward a car standing behind the corner). With a destination the way in is upstream's alone (nav_drive.py:
`way_in` off), but in the turn the van still doesn't speed up until it is around: `_curve`'s speed, or the slowest it has
gone since it began to turn when that is more. So there it only holds the speed; it never slows a turn upstream drives.

The same switch lets Finish turns, if that is on, follow the model's plan a little earlier at a route's corner
(turn_finish.py, patch 136).

Galaxy's switch "Slower, sooner turns" (Driving controls, under "Finish turns"), default OFF: On is the file
/data/starview/turn_speed_on, looked at once a second. Logs `starview.turn_speed` start / end once per turn.
"""
import math
import os

from openpilot.common.constants import CV
from openpilot.starpilot.lateral.model_turn_assist import _plan_dual_probe, get_plan_reach
from openpilot.starpilot.navigation import intent
from openpilot.starpilot.system.starview import turn_curve, turn_finish

KEY = "starview:turn_speed"
LABEL = "Slower, sooner turns"
REASON = ("For the right turns of your route: slows to about 8 mph once the blinker is on (StarPilot itself only slows to 14), and with " +
          "Finish turns on starts turning a little sooner at the corner. In any signalled turn it doesn't speed up again until the van is " +
          "around. Only ever slower, with openpilot on the pedals. Takes effect within a second. With Experimental Navigation on and a " +
          "destination set only the not speeding up stays: the rest it does itself then.")
ON_FILE = turn_finish.EARLY_ON_FILE

MPH = CV.MPH_TO_MS
CHECK_NS = 1_000_000_000        # the switch
ROUTE_READ_NS = 500_000_000     # the corner's angle: at most twice a second
CORNERS = ((45.0, 12.0), (75.0, 8.0), (110.0, 7.0))    # the route line's angle in degrees: mph at the corner
MODIFIERS = turn_finish.TURN_MODIFIERS
NORMAL_ANGLE, SHARP_ANGLE = 90.0, 120.0                # when the route's line doesn't say
BEFORE_BLINKER_M = 15.0         # upstream's slowdown done this much earlier
BRAKE, AT_CORNER_M = 0.9, 17.0  # with the blinker on: m/s2, and at the corner's speed this far before its middle
LAT, LAT_LEFT = 1.2, 2.0        # m/s2
BLINKER_MPH, BLINKER_M = 12.0, 30.0   # a right turn: this speed where its blinker comes on
BLINKER_BRAKE = 0.75
MIN_SPEED = 6 * MPH
MAX_SPEED = 25 * MPH            # the curve part: a turn, not a road's curve
MIN_CURVE = 0.03                # 1/m: a 33 m radius (LAT there: 14 mph, upstream's own target)
LET_GO = 0.03                   # 1/m a second
AFTER_BLINKER_NS = 2_000_000_000
SMOOTH_S = 0.15
PLAN_T, PLAN_MIN_M, PLAN_MAX_M, PLAN_FAR_M, PLAN_REACH_M = 1.3, 4.0, 14.0, 3.0, 7.0    # as turn_finish's plan


def switched_on(path: str | None = None) -> bool:
  return os.path.exists(path or ON_FILE)


def corner_mph(angle: float) -> float | None:
  """The speed for a corner of this many degrees; None for one too shallow to matter."""
  a = abs(angle)
  if not math.isfinite(a) or a < CORNERS[0][0]:
    return None
  for (a0, s0), (a1, s1) in zip(CORNERS, CORNERS[1:], strict=False):
    if a <= a1:
      return s0 + (s1 - s0) * (a - a0) / (a1 - a0)
  return CORNERS[-1][1]


def curve_speed(curve: float, lat: float = LAT) -> float | None:
  """m/s for turning this tight (1/m); None when it isn't a tight turn."""
  if not curve >= MIN_CURVE:
    return None
  return max(math.sqrt(lat / curve), MIN_SPEED)


class TurnSpeed:
  def __init__(self, cp, slowdown_percent: int = intent.DEFAULT_SLOWDOWN_PERCENT, *, on_path: str | None = None,
               route_path: str | None = None, log_event=None):
    self.cp = cp
    self.supported = turn_curve.supported(cp)
    self.way_in = True              # nav_drive.py: False while upstream drives the route's turns
    self.slowdown_percent = slowdown_percent
    self.on_path, self.route_path = on_path or ON_FILE, route_path
    self._log = log_event
    self.on = False
    self._checked_ns = None
    self._angle = None              # (instruction's distance when read, the route line's angle)
    self._angle_ns = None
    self._last_ns = None
    self.side = 0.0                 # the blinker's side as the curve's sign, 0 = none
    self._blinker_ns = 0
    self.curve = 0.0                # the turn's tightest curve, let go slowly (1/m)
    self.slowest = None             # m/s, since the turn began
    self._smooth = 0.0
    self.acting = ""                # "corner" / "curve" while it is what limits the speed

  def _event(self, what: str, **kw):
    if self._log is not None:
      try:
        self._log("starview.turn_speed", what=what, **kw)
      except Exception:
        pass

  def _say(self, why: str, target: float | None, v: float):
    if bool(why) != bool(self.acting):
      self._event("start" if why else "end", why=why or self.acting, v=round(v, 2),
                  target=None if target is None else round(target, 2))
    self.acting = why

  # --- on the way in

  def _corner_angle(self, modifier: str, now_ns: int) -> float | None:
    """The angle for the instruction ahead: the route line's, or a normal / sharp corner when it isn't known."""
    if self._angle_ns is None or not 0 <= now_ns - self._angle_ns < ROUTE_READ_NS:
      self._angle_ns = now_ns
      self._angle = turn_finish.read_route_angle(now_ns, self.route_path)
    if self._angle is not None and self._angle[1] == modifier:
      return self._angle[0]
    return SHARP_ANGLE if modifier.startswith("sharp") else NORMAL_ANGLE

  def _approach(self, sm, now_ns: int) -> float | None:
    nav = intent.current_instruction(sm, now_ns)
    if nav is None or intent.is_phone_navigation(nav):
      return None
    turn, cs = nav.instruction, sm["carState"]
    modifier = str(turn.maneuverModifier)
    if turn.maneuverType != "turn" or modifier not in MODIFIERS or "eft" in modifier:
      return None
    minimum = max(float(self.cp.minSteerSpeed), 0.0)
    traveled = float(cs.vEgo) * ((now_ns - nav.locationMonoTime) / 1e9)
    speed = intent.turn_speed(turn, minimum, self.slowdown_percent, traveled=traveled + BEFORE_BLINKER_M)
    mph = corner_mph(self._corner_angle(modifier, now_ns))
    if speed is None or mph is None:
      return None
    ahead = turn.distanceMeters - traveled
    blinker = max(BLINKER_MPH, mph) * MPH
    speed = min(speed, math.sqrt(blinker * blinker + 2 * BLINKER_BRAKE * max(ahead - BLINKER_M, 0.0)))
    if cs.rightBlinker and not cs.leftBlinker:
      corner = max(mph * MPH, minimum)
      speed = min(speed, math.sqrt(corner * corner + 2 * BRAKE * max(ahead - AT_CORNER_M, 0.0)))
    return speed

  # --- in the turn

  def _no_turn(self):
    self.curve = self._smooth = 0.0
    self.slowest = None

  def _plan_curve(self, model, v: float) -> float:
    try:
      if get_plan_reach(model) < PLAN_REACH_M:
        return 0.0
      near = min(max(PLAN_T * v, PLAN_MIN_M), PLAN_MAX_M)
      return float(_plan_dual_probe(model, near, near + PLAN_FAR_M)) * self.side
    except (AttributeError, TypeError, ValueError, IndexError, OverflowError):
      return 0.0

  def _curve(self, sm, now_ns: int, dt: float) -> float | None:
    cs = sm["carState"]
    v = float(cs.vEgo)
    if cs.leftBlinker != cs.rightBlinker:
      side = -1.0 if cs.leftBlinker else 1.0          # openpilot's curvature is positive to the right
      if side != self.side:
        self.side, self.curve, self._smooth = side, 0.0, 0.0
      self._blinker_ns = now_ns
    elif self.side and now_ns - self._blinker_ns > AFTER_BLINKER_NS:
      self.side = 0.0
    if not self.side or v > MAX_SPEED:
      self._no_turn()
      return None
    model = sm["modelV2"]
    now = max(float(sm["controlsState"].curvature) * self.side, float(model.action.desiredCurvature) * self.side,
              self._plan_curve(model, v), 0.0)
    if not math.isfinite(now):
      return None
    self._smooth += min(dt / SMOOTH_S, 1.0) * (min(now, 0.2) - self._smooth)
    self.curve = max(self._smooth, self.curve - LET_GO * dt)
    speed = curve_speed(self.curve, LAT_LEFT if self.side < 0 else LAT)
    self.slowest = None if speed is None else v if self.slowest is None else min(self.slowest, v)
    return speed if speed is None or self.way_in else max(speed, self.slowest)

  # --- the hook

  def target(self, navigation_target, sm, v_cruise: float, active: bool, now_ns: int):
    """longitudinal_planner.py, right after upstream's navigation ceiling: that target, or ours when it is lower."""
    try:
      if not self.supported:
        return navigation_target
      if self._checked_ns is None or not 0 <= now_ns - self._checked_ns < CHECK_NS:
        self._checked_ns = now_ns
        self.on = switched_on(self.on_path)
      dt = min(max((now_ns - self._last_ns) / 1e9, 0.0), 0.2) if self._last_ns is not None else 0.0
      self._last_ns = now_ns
      cs, cc = sm["carState"], sm["carControl"]
      v = float(cs.vEgo)
      if (not self.on or not active or not self.cp.openpilotLongitudinalControl or not cc.longActive or cs.gasPressed or
          cs.brakePressed or not cs.canValid or cs.canTimeout or not math.isfinite(v) or not math.isfinite(v_cruise)):
        self._no_turn()
        self._say("", None, 0.0)
        return navigation_target
      corner, curve = self._approach(sm, now_ns) if self.way_in else None, self._curve(sm, now_ns, dt)
      ours = min((s for s in (corner, curve) if s is not None), default=None)
      if ours is None or not ours < v_cruise or (navigation_target is not None and navigation_target <= ours):
        self._say("", None, v)
        return navigation_target
      self._say("curve" if curve is not None and ours == curve else "corner", ours, v)
      return ours
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
      return navigation_target


# --- Galaxy's switch (feature_settings_owner: TORQUE page row, and its apply for KEY) ---

def _capability(owner):
  from openpilot.starpilot.feature_capabilities import lateral_supported
  cp = owner.vehicle_params()
  if cp is None or not turn_curve.supported(cp) or not cp.openpilotLongitudinalControl or not lateral_supported(cp):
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
