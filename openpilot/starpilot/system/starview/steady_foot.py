"""Steady foot (patch 137, Dec 29; the owner on cruising: "It goes like you can feel the gas and brakes ... although it's
smooth, but not smooth enough"; "Yes build it").

What 114 minutes of his logs showed (13 of them above 45 mph with openpilot on the pedals):
- The van does what it is asked (0.2 - 0.3 s late, 0.14 - 0.18 m/s2 off); what it is asked is what goes up and down.
- Behind a car the gap is held at 2.0 - 2.1 s like a magnet: every small speed change of the car ahead comes through as
  -0.14 ... +0.20 m/s2. 19 of the 20 let-offs of 0.15 m/s2 or more above 45 mph had a car ahead.
- On an empty road the driving model's speed drifts by 1 - 2 mph every ~12 s, and the gas with it.
- Easing off the gas is the hybrid charging: that is the "brake" he feels, the friction brakes are hardly in it.
StarPilot's jerk settings at 150 / 200 % and a longer follow time change nothing of that; Chill is twice as bad.

So the target the planner sends out (longitudinalPlan.aTarget) goes through a slow filter (`SLOW_S` 8 s) that may be at most
`BAND` 0.22 m/s2 away from what the planner wants: small ups and downs are ridden out, the gap and the speed may float a
little, anything bigger comes through at once. The band closes to nothing when it matters (`_room`): a gap under 1.6 -
1.25 s, closing on the car ahead faster than 1.2 - 2.2 m/s, that car braking more than 0.5 - 0.9 m/s2, braking wanted
(-0.35 - -0.55), a strong push wanted (0.5 - 0.8), under 22 - 13 mph, the blinker, a stop ahead. And it never holds the van
faster than asked when the model's own plan slows down (2 - 4 m/s within its 10 s) or turns (0.9 - 1.5 m/s2 sideways within
5 s), or above the set speed. Off at once for the driver's gas or brake, a stop, a forced slowdown or a collision warning.

Simulated with the real planner behind the cars he followed (750 s above 40 mph): 3.7 -> 1.4 swings a minute. A car ahead
braking at 1, 2 or 4 m/s2 or stopping: the same closest distance and the same hardest brake as without. One slowing very
gently (0.15 m/s2): the gap shrinks to 1.6 s instead of 2.0 before it eases off more.

The planner itself never sees it: its own state (output_a_target, where its next plan starts) stays what it wanted, and
the van's real speed brings the difference back. Hook: longitudinal_planner.py publish, one line after upstream's aTarget
line, plus the import and the object. 4th-gen Sienna, openpilot on the pedals. Galaxy's switch "Steady foot" (Driving
controls, Long Planner), default OFF: On is the file /data/starview/steady_foot_on, looked at once a second.
"""
import math
import os

from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.starpilot.system.starview import turn_curve

KEY = "starview:steady_foot"
LABEL = "Steady foot"
REASON = ("For cruising: keeps the gas steady through small changes instead of copying every one of them. The gap to the car " +
          "ahead and the speed may float a little. When something real happens, a car slowing down, a turn, a stop, openpilot " +
          "takes over right away as before. Takes effect within a second.")
ON_FILE = "/data/starview/steady_foot_on"

BAND = 0.22                     # m/s2: at most this far from what the planner wants
SLOW_S = 8.0
CLOSE_S, OPEN_S = 0.3, 2.0      # the band closes / opens over this long (no jolt)
HARD = -1.0                     # m/s2: braking this hard is passed on as it is, at once
# each from "all of the band" to "none of it"
GAP_S = (1.6, 1.25)
CLOSING = (1.2, 2.2)            # m/s
LEAD_BRAKE = (0.5, 0.9)         # m/s2
BRAKE = (-0.35, -0.55)          # m/s2 wanted
PUSH = (0.5, 0.8)               # m/s2 wanted
SPEED = (10.0, 6.0)             # m/s
FORECAST_DROP = (2.0, 4.0)      # m/s slower within the model's plan
SIDEWAYS, SIDEWAYS_T = (0.9, 1.5), 5.0
OVER_SET = (0.3, 0.9)           # m/s over the set speed
PLAN_N = sum(t <= SIDEWAYS_T for t in ModelConstants.T_IDXS)
CHECK_FRAMES = 20               # the switch: once a second


def switched_on(path: str | None = None) -> bool:
  return os.path.exists(path or ON_FILE)


def room(x: float, limits: tuple) -> float:
  """1 on the first limit's side, 0 on the second's, a straight line between; 0 for a number that isn't one."""
  full, none = limits
  r = (x - none) / (full - none)
  return min(max(r, 0.0), 1.0) if math.isfinite(r) else 0.0


class SteadyFoot:
  def __init__(self, cp, dt: float, *, on_path: str | None = None):
    self.supported = bool(turn_curve.supported(cp) and cp.openpilotLongitudinalControl)
    self.dt = dt
    self.on_path = on_path
    self.on = False
    self._frame = 0
    self.reset(0.0)

  def reset(self, target: float):
    self.target = target if math.isfinite(target) else 0.0      # the slow filter: what goes out
    self.band = 0.0             # how much of BAND is open, 0 - 1
    self.faster = 0.0           # and on the side that pushes the van more than asked

  # --- how much of the band may be open

  def _ease(self, now: float, to: float) -> float:
    return min(max(to, now - self.dt / CLOSE_S), now + self.dt / OPEN_S)

  @staticmethod
  def _comfort(wish: float, v: float, leads) -> float:
    c = min(room(wish, BRAKE), room(wish, PUSH), room(v, SPEED))
    for lead in leads:
      if lead.present:
        c = min(c, room(lead.dRel / max(v, 1.0), GAP_S), room(v - lead.vLead, CLOSING), room(-lead.aLeadK, LEAD_BRAKE))
    return c

  @staticmethod
  def _faster(v: float, v_cruise: float, model) -> float:
    """The part of the band that may push the van more than asked."""
    speeds, yaw = model.velocity.x, model.orientationRate.z
    if len(speeds) < PLAN_N or len(yaw) < PLAN_N:
      return 0.0
    drop = speeds[0] - min(speeds)
    sideways = max(abs(yaw[i] * speeds[i]) for i in range(PLAN_N))
    return min(room(drop, FORECAST_DROP), room(sideways, SIDEWAYS), room(v - v_cruise, OVER_SET))

  # --- the hook

  def hold(self, planner, sm) -> float:
    """longitudinal_planner.py publish: the planner's target, held steady."""
    wish = float(planner.output_a_target)
    if not self.supported:
      return wish
    if self._frame % CHECK_FRAMES == 0:
      self.on = switched_on(self.on_path)
    self._frame += 1
    try:
      cs, stop = sm["carState"], planner.force_stop_plan
      v = float(cs.vEgo)
      if (not self.on or not math.isfinite(wish) or not sm["carControl"].longActive or not sm["selfdriveState"].enabled or cs.gasPressed or
          cs.brakePressed or cs.standstill or not cs.canValid or cs.canTimeout or planner.fcw or planner.output_should_stop or
          stop.forcing or stop.should_stop or sm["controlsState"].forceDecel or sm["modelV2"].action.shouldStop or wish <= HARD):
        self.reset(wish)
        return wish
      radar = sm["radarState"]
      calm = 0.0 if cs.leftBlinker or cs.rightBlinker or stop.approach_distance_m > 0.0 else self._comfort(wish, v, (radar.leadOne, radar.leadTwo))
      faster = self._faster(v, float(cs.vCruise) / 3.6, sm["modelV2"])
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
      self.reset(wish)
      return wish
    self.band, self.faster = self._ease(self.band, calm), self._ease(self.faster, min(calm, faster))
    self.target += (wish - self.target) * self.dt / SLOW_S
    self.target = min(max(self.target, wish - BAND * self.band), wish + BAND * self.faster)
    return self.target


# --- Galaxy's switch (feature_settings_owner: Long Planner page row, and its apply for KEY) ---

def _capability(owner):
  cp = owner.vehicle_params()
  if cp is None or not turn_curve.supported(cp) or not cp.openpilotLongitudinalControl:
    return None
  return (str(cp.carFingerprint), KEY)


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
                     available=bool(configurable and owner.authority("long")), default_value="Off",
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
