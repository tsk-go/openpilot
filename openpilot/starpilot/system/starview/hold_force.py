"""The right steering force at low speed (patch 132, Dec 28; owner: "go through every possibility that makes the steering
overshoot or under steer ... fix this once and for all").

What was measured (47 minutes of the owner's logs, Dec 16 - 20, and 31 other 4th-gen Siennas out of commaCarSegments):

- openpilot expects the force a curve needs to follow the van's sideways acceleration alone (one factor for every speed,
  latAccelFactor, learned only above 34 mph). At low speed that is not what holds the wheel: the tyres scrub and the wheel
  pulls back with its own angle, about with the square root of it. Holding the wheel still at 90 - 160 degrees took 0.34
  more than the formula said (1.0 = 1500), at 200 degrees and more 0.50 more - twice what was expected.
- The rest had to come from the correction, which needs an error to work on: in slow steady turns the wheel stood at 75 -
  90 % of what was asked, and it got there 0.7 s after the ask (the model is told 0.44 s). That correction is steep at
  low speed and runs into Toyota's force ramp, so it overshoots on the way back.

So, on the 4th-gen Sienna, on the finished command (`HoldForce.apply`, controlsd's hook after LaC.update):

- `extra`: the force that holds the asked wheel angle, ACCEL(v) x sideways acceleration + ANGLE(v) x sqrt(angle / 100),
  against the formula's; SHARE of what is missing is added, toward the turn only, at most MOST.
- the low-speed part of StarPilot's correction (its lsf term) is brought down to SOFTER of itself.
- Turn Assist, which adds a guess at the same missing force in signalled turns, gives back what is added here.
- In full to 16 mph, gone by 25 mph; from 1 to 3 mph it comes in; nothing with the driver's hand on the wheel (gone in
  0.2 s, back over 0.5 s). The total stays within the controller's own limit (steer_max); Toyota's ramps, the EPS limit
  and the panda come after it, unchanged (see "Protected" in CLAUDE.md: nothing of that set is touched or read here).

Driven by the real controller through a simulated van made from the same logs (25 minutes, Turn Assist on; "error" is the
wheel against the angle asked 0.44 s before, below 20 mph):

                              slow turns                    error in curves of     small corrections
                              reach   late    over 115 %    8 - 30    over 30 deg  at 6 - 10 mph
  as it was                   87 %    0.83 s  none          9.0       47 deg       6.5 deg
  faster ramp alone (126)     94 %    0.53 s  none          7.8       41           5.7
  this alone                  87 %    0.75 s  none          7.9       45           5.2
  both                        92 %    0.51 s  none          6.7       39           4.3

(the logs themselves: 91 %, 0.71 s). The ramp is what makes the big turns quicker; this is for the slow curves and the
stop-and-go, and it keeps the quicker ramp from overshooting. It held with the van 30 % quicker or slower, needing 25 % less
or more force. With a wrong steer ratio (17.8) both oversteer: fork fix 10 keeps the learned one.

Galaxy's row "Right steering force at low speed" (Driving controls, under "Build steering force faster at low speed"),
default Off; On is the file /data/starview/hold_force_on, looked at once a second from a thread of its own.
"""
import math
import os
import threading

from openpilot.starpilot.system.starview import turn_curve

KEY = "starview:hold_force"
LABEL = "Right steering force at low speed"
REASON = ("In slow, sharp turns openpilot expects to need about half the force the van's wheel really takes, so it turns in " +
          "late and short, then overshoots catching up. This adds the missing force, as measured on the van, and softens the " +
          "catching up. Below 16 mph, gone by 25; nothing while your hand is on the wheel. Best together with Build steering " +
          "force faster at low speed. Takes effect within a second.")
ON_FILE = "/data/starview/hold_force_on"

SPEEDS = (0.8, 2.0, 3.3, 5.0, 7.5, 11.0, 20.0)          # m/s
ACCEL = (0.05, 0.08, 0.12, 0.15, 0.20, 0.30, 0.45)      # force (1.0 = 1500) per m/s2 of sideways acceleration
ANGLE = (0.35, 0.45, 0.55, 0.60, 0.65, 0.55, 0.15)      # force at 100 degrees of wheel, with the square root of the angle
STEER_RATIO = 15.6              # the van's real one, by its turn rate: the same from 15 to 400 degrees
WHEELBASE = 3.06
SLIP = 0.00123                  # the vehicle model's understeer, 1 / (m/s)^2
SHARE = 0.6                     # more overshoots: 0.8 in 11 % of the logged turns instead of 6
MOST = 0.45
SOFTER = 0.6
FULL_SPEED, NO_SPEED = 7.0, 11.0
FROM_SPEED, IN_SPEED = 0.5, 1.5
SMALL_ANGLE = 3.0               # degrees: below it the square root is eased to a straight line

DT = 0.01
IN_S, OUT_S = 0.5, 0.2
INTERVAL_S = 1.0

# StarPilot's low-speed term (starpilot/lateral/torque_shaping.py), read there so that it follows upstream
LSF_MIN_SPEED = 1.0
STARPILOT_LOG_VERSION = 2       # torqueState.version of StarPilot's controller; the stock one has no such term

supported = turn_curve.supported


def switched_on(path: str | None = None) -> bool:
  return os.path.exists(path or ON_FILE)


def _interp(x: float, xs, ys) -> float:
  if x <= xs[0]:
    return ys[0]
  for i in range(1, len(xs)):
    if x <= xs[i]:
      return ys[i - 1] + (x - xs[i - 1]) / (xs[i] - xs[i - 1]) * (ys[i] - ys[i - 1])
  return ys[-1]


def share_of_speed(v: float) -> float:
  return _interp(v, (FROM_SPEED, IN_SPEED, FULL_SPEED, NO_SPEED), (0.0, 1.0, 1.0, 0.0))


def wheel_angle(curvature: float, v: float) -> float:
  """Degrees of wheel for this curve, same sign."""
  return math.degrees(curvature * WHEELBASE * STEER_RATIO * (1 + SLIP * v * v))


def holding_force(curvature: float, v: float) -> float:
  """What holds the wheel in this curve (1.0 = 1500), same sign as the curve."""
  angle = wheel_angle(curvature, v)
  size = math.sqrt(abs(angle) / 100) * min(abs(angle) / SMALL_ANGLE, 1.0)
  return _interp(v, SPEEDS, ACCEL) * curvature * v * v + math.copysign(_interp(v, SPEEDS, ANGLE) * size, angle)


def extra(curvature: float, v: float, factor: float) -> float:
  """The share of what the formula (acceleration / factor) misses: toward the curve, never against it."""
  missing = (holding_force(curvature, v) - curvature * v * v / factor) * SHARE
  return max(-MOST, min(MOST, missing)) if missing * curvature > 0 else 0.0


def low_speed_term(v: float) -> float:
  from openpilot.starpilot.lateral.torque_shaping import LOW_SPEED_X, LOW_SPEED_Y
  return (_interp(v, LOW_SPEED_X, LOW_SPEED_Y) / max(v, LSF_MIN_SPEED)) ** 2


class HoldForce:
  def __init__(self, cp, *, live: bool = True, path: str | None = None):
    self.supported = supported(cp)
    self.path = path or ON_FILE
    self.on = self.supported and switched_on(self.path)
    self.amount = 0.0
    self.added = 0.0              # what it changed the command by, last frame (for tests)
    self._stop = threading.Event()
    if self.supported:
      low_speed_term(1.0)         # imported before the first control frame
      if live:
        threading.Thread(target=self._run, name="hold-force", daemon=True).start()

  def _run(self):
    while not self._stop.wait(INTERVAL_S):
      try:
        self.on = switched_on(self.path)
      except OSError:
        pass

  def close(self):
    self._stop.set()

  def update(self, steer: float, log, *, curvature: float, v: float, active: bool, pressed: bool, factor: float, limit: float) -> float:
    """The controller's command (left positive, 1.0 = 1500), its own log (torqueState, sideways acceleration, right
    positive), the asked curve (right positive). Returns the command to send."""
    self.added = 0.0
    target = 1.0 if self.on and active and not pressed else 0.0
    self.amount = min(self.amount + DT / IN_S, target) if self.amount < target else max(self.amount - DT / OUT_S, target)
    if not active:
      self.amount = 0.0
    weight = self.amount * share_of_speed(v)
    if not (self.supported and weight > 0.0 and factor > 0.0 and limit > 0.0 and log.active):
      return steer
    total = (log.p + log.i + log.d + log.f) / factor                # before its limit, right positive
    changed = weight * extra(curvature, v, factor)
    if int(log.version) == STARPILOT_LOG_VERSION:
      changed -= weight * (1 - SOFTER) * low_speed_term(v) * (log.desiredLateralAccel - log.actualLateralAccel) / factor
    if not math.isfinite(total + changed + steer):                  # min / max would turn a NaN into the limit
      return steer
    clip = lambda x: max(-limit, min(limit, x))
    before, after = clip(total), clip(total + changed)
    other = -steer - before                                         # Turn Assist's part (and whatever else came after)
    if other * (after - before) > 0:
      other = math.copysign(max(abs(other) - abs(after - before), 0.0), other)
    out = -clip(after + other)
    self.added = out - steer
    return out

  def apply(self, controls, steer: float, CS, CC, log) -> float:
    """controlsd's hook, right after LaC.update."""
    if not (self.on or self.amount > 0.0):
      return steer
    try:
      lac = controls.LaC
      return self.update(steer, log, curvature=float(controls.desired_curvature), v=float(CS.vEgo), active=bool(CC.latActive),
                         pressed=bool(CS.steeringPressed), factor=float(lac.torque_params.latAccelFactor), limit=float(lac.steer_max))
    except (AttributeError, TypeError, ValueError, OverflowError):
      return steer


def controls_steer(controls, steer: float, CS, CC, log) -> float:
  """Controls made without __init__ (some upstream tests) have none of ours: the command as it is."""
  owner = getattr(controls, "hold_force", None)
  return steer if owner is None else owner.apply(controls, steer, CS, CC, log)


# --- Galaxy's switch (feature_settings_owner: TORQUE page row, and its apply for KEY) ---

def _capability(owner):
  from openpilot.starpilot.feature_capabilities import lateral_supported   # steering at all (the SecOC key, safety)
  cp = owner.vehicle_params()
  if cp is None or not supported(cp) or not lateral_supported(cp):
    return None
  return (str(cp.carFingerprint), str(cp.steerControlType), KEY)


def rows(owner, configurable: bool) -> tuple:
  from openpilot.starpilot.ui.feature_settings_state import FeatureRow
  capability = _capability(owner)
  if capability is None:
    return ()
  on = switched_on()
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
      with open(ON_FILE, "w") as f:
        f.write("1\n")
  except OSError:
    return False
  return switched_on() == (request.value == "On")
