"""Smooth wheel (patch 145, Dec 29): the wheel no longer sticks and jumps, or swings back and forth.

Two things in the 4th-gen Sienna's logs, one cause: nothing in the steering looks at how fast the wheel itself moves.

- It sticks. The wheel stands still while the force builds, breaks loose, jumps 1.5 - 2.5 degrees in 0.2 s and stands
  still again: 25 times a minute at 3 - 16 mph, 17 at 16 - 30, 5 - 7 above.
- It can wobble. Dec 29, stop-and-go at 12 - 16 mph with the navigation model (Hairpin): 10 degrees each way every 1.3 s
  for 18 s. The model steers against the van's own sway, the force can't follow that fast (it sat on Toyota's ramp 93 % of
  the time), the wheel comes late and the van sways the other way. Hairpin answers a sway 3 - 6 times harder than the
  models before it (0.65 of it at about one a second; 0.24 and 0.10), which is why it hadn't shown before.

So, on the finished command (`SmoothWheel.apply`, controlsd's hook after hold_force's):

- `DAMPING`: force against the wheel's own speed;
- `PUSH`: a small force toward the angle that is wanted `AHEAD` seconds from now while the wheel stands still, gone once
  it moves that way at `MOVING`;
- together at most `MOST` (225 of 1500), and not in real turns: gone from 40 to 60 degrees of wheel, and when the wanted
  angle itself moves fast (40 - 80 degrees/s). Nothing with a hand on the wheel, a blinker on, under 2 mph or above
  33 mph (Auto Learn and torqued learn from there on, and the wheel sticks far less).

In a simulated van with the real controller's copy, a wheel that sticks as the logs show (five different ones) and a model
that answers like Hairpin:

                                        as it was   with this
  jumps a minute, 3 - 16 mph            22          14, and half the size
  jumps a minute, 16 - 30 mph           19          11
  wheel against the wanted angle                    12 - 15 % closer
  after one jerk at 16 mph it wobbles   50 %        never; one already going stops
  place in the lane, big turns                      the same

The controller, Toyota's ramps, the EPS limit and the panda's checks come as they were: this changes the command before
them, never past the controller's own limit ("Protected" in CLAUDE.md: nothing of that set is touched or read here).

Galaxy's row "Smooth wheel" (Driving controls, under "Right steering force at low speed"), default Off; On is the file
/data/starview/smooth_wheel_on, looked at once a second from a thread of its own.
"""
import math
import os
import threading
from collections import deque

from openpilot.starpilot.system.starview import turn_curve

KEY = "starview:smooth_wheel"
LABEL = "Smooth wheel"
REASON = ("Softly holds back the wheel's own movement below 30 mph, so it doesn't swing back and forth in stop-and-go, and helps " +
          "it off when it sticks, so it doesn't go in steps. Leaves real turns alone, and does nothing while your hand is on the " +
          "wheel or the blinker is on. Takes effect within a second.")
ON_FILE = "/data/starview/smooth_wheel_on"

DAMPING = 0.012                 # force (1.0 = 1500) per degree/s of wheel
PUSH = 0.06
PUSH_ANGLE = 1.5                # degrees off the wanted angle for all of it
MOVING = 2.0                    # degrees/s toward it: the push is gone
AHEAD = 0.2                     # s
MOST = 0.15
STEP = 0.03                     # a frame at most
SPEEDS, SHARE = (1.0, 2.0, 12.0, 14.75), (0.0, 1.0, 1.0, 0.0)         # m/s: 27 - 33 mph out
ANGLES, WANTED = (40.0, 60.0), (40.0, 80.0)                           # degrees; degrees/s of the wanted angle

DT = 0.01
RATE_TAU = 0.04                 # the angle comes in steps of 0.06 degrees
WANTED_TAU, WANTED_FRAMES = 0.08, 6
JUMP = 5.0                      # degrees in one frame: the sensor's zero moved, not the wheel
IN_S, OUT_S = 0.5, 0.2
INTERVAL_S = 1.0
BUFFER = 128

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


def _clip(x: float, most: float) -> float:
  return max(-most, min(most, x))


class SmoothWheel:
  def __init__(self, cp, *, live: bool = True, path: str | None = None):
    self.supported = supported(cp)
    self.path = path or ON_FILE
    self.on = self.supported and switched_on(self.path)
    self.amount = 0.0
    self.added = 0.0              # what it changes the command by (left positive, 1.0 = 1500)
    self._stop = threading.Event()
    self._reset()
    if self.supported and live:
      threading.Thread(target=self._run, name="smooth-wheel", daemon=True).start()

  def _run(self):
    while not self._stop.wait(INTERVAL_S):
      try:
        self.on = switched_on(self.path)
      except OSError:
        pass

  def close(self):
    self._stop.set()

  def _reset(self):
    self.angle = None
    self.rate = self.wanted_rate = 0.0
    self.asked = deque(maxlen=BUFFER)
    self.amount = self.added = 0.0

  def _wanted(self, frames: int, to_angle) -> float:
    return to_angle(self.asked[max(len(self.asked) - 1 - frames, 0)])

  def update(self, steer: float, *, angle: float, curvature: float, to_angle, v: float, active: bool, pressed: bool,
             blinker: bool, delay: float, limit: float) -> float:
    """steer: the command so far (left positive, 1.0 = 1500). angle: the wheel's (left positive, degrees). curvature: the
    asked curve (right positive), `to_angle` turns one into degrees of wheel. Returns the command to send."""
    if not (self.supported and active and all(map(math.isfinite, (steer, angle, curvature, v, delay)))):
      self._reset()
      return steer
    moved = 0.0 if self.angle is None else angle - self.angle
    self.angle = angle
    if abs(moved) < JUMP:
      self.rate += DT / (RATE_TAU + DT) * (moved / DT - self.rate)
    self.asked.append(curvature)
    target = 1.0 if self.on and not pressed and not blinker else 0.0
    self.amount = min(self.amount + DT / IN_S, target) if self.amount < target else max(self.amount - DT / OUT_S, target)
    weight = self.amount * _interp(v, SPEEDS, SHARE)

    behind = max(int((delay - AHEAD) / DT), 0)                      # the wheel comes `delay` after the ask
    wanted = self._wanted(behind, to_angle)
    was = self._wanted(behind + WANTED_FRAMES, to_angle)
    self.wanted_rate += DT / (WANTED_TAU + DT) * ((wanted - was) / (WANTED_FRAMES * DT) - self.wanted_rate)

    force = 0.0
    if weight > 0.0:
      side = _clip((wanted - angle) / PUSH_ANGLE, 1.0)
      moving = min(abs(self.rate) / MOVING, 1.0) if self.rate * side > 0 else 0.0
      force = _clip(PUSH * side * (1.0 - moving) - DAMPING * self.rate, MOST) * weight
      force *= _interp(abs(angle), ANGLES, (1.0, 0.0)) * _interp(abs(self.wanted_rate), WANTED, (1.0, 0.0))
    if not math.isfinite(force):
      self._reset()
      return steer
    self.added += _clip(force - self.added, STEP)
    if self.added == 0.0:
      return steer
    # never past the controller's own limit, and never less than it was sending beyond that
    return max(min(steer, -limit), min(max(steer, limit), steer + self.added))

  def apply(self, controls, steer: float, CS, CC, lp, delay: float) -> float:
    """controlsd's hook, right after hold_force's."""
    if not (self.on or self.added != 0.0 or self.amount > 0.0):
      if self.angle is not None:                                    # switched off: nothing old left for the next time
        self._reset()
      return steer
    try:
      v, roll, offset, model = float(CS.vEgo), float(lp.roll), float(lp.angleOffsetDeg), controls.VM

      def to_angle(curvature):
        return math.degrees(model.get_steer_from_curvature(-curvature, v, roll)) + offset
      return self.update(steer, angle=float(CS.steeringAngleDeg), curvature=float(controls.desired_curvature), to_angle=to_angle,
                         v=v, active=bool(CC.latActive), pressed=bool(CS.steeringPressed),
                         blinker=bool(CS.leftBlinker or CS.rightBlinker), delay=float(delay), limit=float(controls.LaC.steer_max))
    except (AttributeError, TypeError, ValueError, OverflowError, ZeroDivisionError):
      return steer


def controls_steer(controls, steer: float, CS, CC, lp, delay: float) -> float:
  """Controls made without __init__ (some upstream tests) have none of ours: the command as it is."""
  owner = getattr(controls, "smooth_wheel", None)
  return steer if owner is None else owner.apply(controls, steer, CS, CC, lp, delay)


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
