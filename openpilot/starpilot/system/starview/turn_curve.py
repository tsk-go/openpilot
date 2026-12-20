"""The whole curve in slow turns (patch 103, Dec 15; owner, about turning onto another street from a stop: "the plan
giving up in tight corners").

modeld turns the driving model's sideways push (its action: lateral acceleration) into a curve by dividing it by the
speed squared - but since comma's #39182 (our Nov 3 sync) by at least 2.5 m/s (5.6 mph) squared, against wobble at a
crawl. So below 5.6 mph the van gets only part of the curve the model asks for: 68 % at 4.6 mph, 51 % at 4 mph, 13 % at
2 mph. Upstream's creep-turn correction (modeld creep_turn_correction) adds back at most 0.016 / m - about 50 degrees of
the Sienna's wheel - and only slowly, while a corner onto another street is 0.08 - 0.15 / m (250 - 470 degrees). Turns
from a stop start late and wide, and the wheel then has to catch up fast.

On the 4th-gen Sienna, while openpilot is making a turn - the turn desire modeld gives the model (Automatic Turn
Initiation, the route's turn, the tablet's turn) - between 0.3 and 2.5 m/s, the curve is the model's push over the real
speed squared (floored at 1 m/s, comma's MIN_SPEED, as it was before #39182), and only toward the turn: a push the other
way (the end of the turn, a correction) keeps upstream's value. It eases in and out over half a second, and at 2.5 m/s it
equals upstream's, so nothing jumps. Steering must be active and the driver's hands off. Everything else - crawling
straight, stop-and-go, lane changes, other cars - keeps the 2.5 m/s floor (and Low Speed Smoothing stays as it is: it
never acts with a blinker on).

Sides (patch 108, Dec 16 evening): openpilot's curvature is positive to the RIGHT (controlsd: curvature =
-VM.calc_curvature(...)), the other way from the wheel angle. The model's curve in the owner's logged turns: a left turn
-0.086 / m with the wheel at +209 degrees, a right turn +0.078 / m at -194 degrees. Until patch 108 this file took left
as positive, so it never lifted a curve toward the turn - only a push away from it (the end of a turn, a correction),
up to 6 times at 1 m/s.

It only acts when upstream's curve is exactly the push over max(2.5 m/s, speed) squared (the models whose action is a
lateral acceleration: the shipped one, catalog v15 / v16); any other model, smoothing or filter leaves it alone.

Galaxy's switch "Full curve in slow turns" (Driving controls, under the steering force limit), default On. It isn't a
param (the comma's list is compiled in): Off is the file /data/starview/turn_curve_off, which modeld looks at once a
second from a thread of its own. Hooks in modeld.py: the import, `TurnCurve(CP)` beside StarViewLanes, and
`turn_curve.update(...)` right after the action is made (before it becomes prev_action, so the model's own prev_action
input is its push again).
"""
import math
import os
import threading

from openpilot.cereal import log
from openpilot.starpilot.system.starview import parallax_mode

KEY = "starview:turn_curve"
LABEL = "Full curve in slow turns"
REASON = ("Below 5.6 mph openpilot steers only part of the curve the driving model plans, against wobble. While " +
          "openpilot makes a turn, this steers the whole curve, so turns from a stop don't start late and wide. " +
          "Straight driving and stop-and-go keep the stock rule. Takes effect within a second.")
OFF_FILE = "/data/starview/turn_curve_off"
FINGERPRINTS = ("TOYOTA_SIENNA_4TH_GEN",)

UPSTREAM_FLOOR = 2.5          # m/s: modeld's max(2.5, v_ego) for action models (#39182)
FLOOR = 1.0                   # m/s: drive_helpers.MIN_SPEED, the floor before #39182
MIN_SPEED = 0.3               # m/s: modeld's MIN_LAT_CONTROL_SPEED (below it modeld holds the last curve)
RAMP_S = 0.5
DT = 0.05                     # modeld's frame (DT_MDL)
INTERVAL_S = 1.0

SIDES = {log.Desire.turnLeft: -1.0, log.Desire.turnRight: 1.0}   # the sign of a curve toward the turn (right = +)
DRIVE = ("drive", "low")


def supported(cp) -> bool:
  try:
    return (str(cp.carFingerprint) in FINGERPRINTS and str(cp.steerControlType).split(".")[-1] == "torque" and
            not cp.notCar and not cp.passive and not cp.dashcamOnly)
  except AttributeError:
    return False


def switched_on(path: str | None = None) -> bool:
  return not os.path.exists(path or OFF_FILE)


def full_curve(push: float, v_ego: float) -> float:
  """The curve for the model's push at this speed, with the pre-#39182 floor."""
  return push / max(FLOOR, v_ego) ** 2


def upstream_curve(push: float, v_ego: float) -> float:
  return push / max(UPSTREAM_FLOOR, v_ego) ** 2


def steering_hands_off(cs, cc) -> bool:
  return bool(cc.latActive and cs.canValid and not (cs.canTimeout or cs.steeringPressed or cs.steerFaultTemporary or
                                                    cs.steerFaultPermanent) and str(cs.gearShifter) in DRIVE)


class TurnCurve:
  def __init__(self, cp, *, live: bool = True, path: str | None = None):
    self.supported = supported(cp) and not parallax_mode.ON   # Parallax (parallax branch) steers its slow turns itself
    self.path = path or OFF_FILE
    self.on = self.supported and switched_on(self.path)
    self.amount = 0.0
    self.side = 0.0             # the turn being eased in or out: the sign of its curve (-1 left, 1 right)
    self.last_lift = 0.0        # 1/m added this frame (for tests and logs)
    self._stop = threading.Event()
    if self.supported and live:
      threading.Thread(target=self._run, name="turn-curve", daemon=True).start()

  def _run(self):
    while not self._stop.wait(INTERVAL_S):
      try:
        self.on = switched_on(self.path)
      except OSError:
        pass

  def close(self):
    self._stop.set()

  def update(self, action, model_output, v_ego: float, desire: int, sm) -> None:
    """modeld's hook, every model frame, on the action it just made (changed in place). While the turn lasts the lift
    eases in; when it ends (no turn desire, the driver's hands, steering off) it eases out toward the same side, so the
    curve never drops at once. A push the other way, another model's units or a held curve (under 0.3 m/s) get
    upstream's curve as it is."""
    self.last_lift = 0.0
    if not self.supported:
      return
    lifted, active = None, False
    try:
      push = float(model_output["action"][0, 0]) if "action" in model_output else math.nan
      curve = float(action.desiredCurvature)
      side = SIDES.get(desire, 0.0)
      active = bool(self.on and side and MIN_SPEED < v_ego < UPSTREAM_FLOOR and
                    steering_hands_off(sm["carState"], sm["carControl"]))
      if active:
        self.side = side
      toward = self.side if self.amount > 0. or active else 0.0
      if (toward and MIN_SPEED < v_ego and math.isfinite(push) and push * toward > 0. and
          math.isclose(curve, upstream_curve(push, v_ego), rel_tol=1e-5, abs_tol=1e-9)):
        lifted = full_curve(push, v_ego)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
      lifted, active = None, False
    target = 1.0 if active and lifted is not None else 0.0
    step = DT / RAMP_S
    self.amount = min(self.amount + step, target) if self.amount < target else max(self.amount - step, target)
    if self.amount <= 0.:
      self.side = 0.0
    if lifted is None or self.amount <= 0.:
      return
    self.last_lift = (lifted - curve) * self.amount
    action.desiredCurvature = float(curve + self.last_lift)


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
