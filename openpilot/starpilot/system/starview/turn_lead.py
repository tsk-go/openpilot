"""Start turns sooner (patch 125, Dec 24; the owner: "the eps doesn't allow more than 100 ... can we change it on low
speeds", then "I will do 1 and 2" to asking for the turn sooner and to a faster force ramp, opendbc's starview_ramp.py).

In 81 logged slow turns the van's wheel ran a median 0.74 s behind openpilot's ask; the driving model is told to allow
0.44 s (lateralDelay). So on the 4th-gen Sienna, while modeld gives the model a turn desire and the van's curve is still
behind the ask, the ask is moved ahead by a chosen 0.2 / 0.35 / 0.5 s along the model's own plan:

- The plan's curve (yaw rate / speed, modelV2.orientationRate and velocity) `PLAN_FROM_S` ahead - about where the ask
  already is - against the same plan the chosen time further on. What the plan grows by toward the turn in that time is
  added to the ask, smoothed over 0.1 s, at most `MAX_ADD` (0.03 / m). Never against the turn and never less than the
  model's own ask; when the plan stops growing there is nothing to add, so it is over by the middle of the turn.
- Only while the ask isn't falling (the model straightening out is left alone), the ask points into the turn, the van's
  own curve is less than the ask, the driver isn't steering (two frames in a row: with the wheel spinning fast the
  "pressed" reading blinks for one, patch 115), steering is on and the gear is drive.
- In full up to 20 mph, gone by 25 mph; from 0.5 m/s.

Replayed open loop on 39 turn-ins of the owner's drives (Dec 16 - 20): the ask comes 0.1 / 0.2 / 0.3 s sooner on
average, and it was more than 0.02 / m above both the model's ask then and its ask that much later in 0 / 0.3 / 0.9 % of
the frames. It is applied to the message modeld sends (like turn_finish, right before it, so Finish turns' floor meets
the moved ask instead of adding to it): the model's prev_action input stays its own.

openpilot's curvature is positive to the right (turn_curve.SIDES). Galaxy's row "Start turns sooner" (Driving controls,
under "Finish turns"), default Off; the choice is /data/starview/turn_lead (seconds), looked at once a second. Logs
`starview.turn_lead` once per turn it acted in.
"""
import math
import os
import threading
from collections import deque

from openpilot.starpilot.system.starview import parallax_mode, turn_curve

KEY = "starview:turn_lead"
LABEL = "Start turns sooner"
LEADS = {"Off": 0.0, "A little (0.2 s)": 0.2, "Medium (0.35 s)": 0.35, "More (0.5 s)": 0.5}
REASON = ("The steering wheel runs behind openpilot in slow, sharp turns. This asks for the turn a moment earlier, along " +
          "the path the driving model already plans, until the wheel has caught up. Only with a turn on, below 20 mph " +
          "(gone by 25). Start with A little: too much can cut a corner. Takes effect within a second.")
SETTING = "/data/starview/turn_lead"

DT = 0.05                       # modeld's frame
INTERVAL_S = 1.0
PLAN_FROM_S = 0.4               # about the delay the model already allows for (lateralDelay 0.44 s on the Sienna)
MAX_ADD = 0.03                  # 1/m
SMOOTH_S = 0.1
FULL_SPEED = 20 * 0.44704       # m/s: in full up to here ...
NO_SPEED = 25 * 0.44704         # ... and nothing from here
MIN_SPEED = 0.5
ASK_FRAMES = 4                  # the ask against 0.2 s ago ...
ASK_FALL = 0.002                # ... falling more than this (1/m): the model is straightening out
PRESSED_FRAMES = 2              # the driver's hand, in a row
PLAN_MIN_V = 1.0                # the plan's yaw rate over at least this speed (comma's MIN_SPEED)
DRIVE = turn_curve.DRIVE
SIDES = turn_curve.SIDES        # the sign of a curve toward the turn: left -1, right +1


def lead_setting(path: str | None = None) -> float:
  """The chosen lead in seconds: no file, or anything that isn't a choice = off."""
  try:
    with open(path or SETTING) as f:
      value = float(f.read().strip())
  except (OSError, ValueError):
    return 0.0
  return value if value in LEADS.values() else 0.0


def label(value: float) -> str:
  return next((name for name, lead in LEADS.items() if lead == value), "Off")


def speed_share(v: float) -> float:
  """1 up to 20 mph, 0 from 25 mph."""
  return min(max((NO_SPEED - v) / (NO_SPEED - FULL_SPEED), 0.0), 1.0)


def _at(times, values, t: float) -> float:
  """`values` at t on the plan's own time grid (linear; the plan's times rise)."""
  last = len(times) - 1
  for i in range(last):
    if t <= times[i + 1]:
      span = times[i + 1] - times[i]
      f = (t - times[i]) / span if span > 1e-6 else 0.0
      return values[i] + min(max(f, 0.0), 1.0) * (values[i + 1] - values[i])
  return values[last]


def plan_growth(model, lead: float) -> float:
  """How much the plan's curve grows from PLAN_FROM_S ahead to `lead` further on (1/m, right positive)."""
  t, yaw, vt, vx = model.orientationRate.t, model.orientationRate.z, model.velocity.t, model.velocity.x
  if len(t) < 2 or len(t) != len(yaw) or len(vt) != len(vx) or len(vt) < 2:
    return 0.0
  curve = lambda s: _at(t, yaw, s) / max(_at(vt, vx, s), PLAN_MIN_V)
  grown = curve(PLAN_FROM_S + lead) - curve(PLAN_FROM_S)
  return grown if math.isfinite(grown) else 0.0


class TurnLead:
  def __init__(self, cp, *, live: bool = True, setting_path: str | None = None, log_event=None):
    self.supported = turn_curve.supported(cp) and not parallax_mode.ON   # Parallax aims ahead by itself (parallax_aim)
    self.setting_path = setting_path or SETTING
    self.lead = lead_setting(self.setting_path) if self.supported else 0.0
    self._log = log_event
    self._asks = deque(maxlen=ASK_FRAMES + 1)
    self.add = 0.0                    # what is added now, toward the turn (1/m)
    self.side = 0.0
    self.pressed = 0                  # frames in a row
    self.peak = 0.0
    self.frames = 0                   # frames it moved the ask (for tests and logs)
    self._stop = threading.Event()
    if self.supported and live:
      threading.Thread(target=self._run, name="turn-lead", daemon=True).start()

  def _run(self):
    while not self._stop.wait(INTERVAL_S):
      self.lead = lead_setting(self.setting_path)

  def close(self):
    self._stop.set()

  def _end(self):
    if self.peak > 0.0 and self._log is not None:
      try:
        self._log("starview.turn_lead", side="left" if self.side < 0 else "right", lead=self.lead,
                  peak=round(self.peak, 4), frames=self.frames)
      except Exception:
        pass
    self._asks.clear()
    self.add = self.side = self.peak = 0.0
    self.frames = 0

  def _wanted(self, model, ask: float, v: float, sm) -> float:
    """What to add toward the turn now (1/m), before smoothing."""
    cs, cc = sm["carState"], sm["carControl"]
    if (not cc.latActive or self.pressed >= PRESSED_FRAMES or not cs.canValid or cs.canTimeout or str(cs.gearShifter) not in DRIVE or
        not MIN_SPEED <= v < NO_SPEED or ask <= 0.0):
      return 0.0
    if len(self._asks) > ASK_FRAMES and ask < self._asks[0] - ASK_FALL:
      return 0.0                      # the model is straightening out
    if not float(sm["controlsState"].curvature) * self.side < ask:
      return 0.0                      # the van already turns as asked
    return min(max(plan_growth(model, self.lead) * self.side, 0.0), MAX_ADD) * speed_share(v)

  def update(self, model, v_ego: float, desire: int, sm) -> None:
    """modeld's hook, every model frame, on the modelV2 message it is about to send, right before Finish turns: its
    action's curve toward the turn is raised by what the plan grows, never lowered."""
    try:
      self.pressed = self.pressed + 1 if sm["carState"].steeringPressed else 0
      side = SIDES.get(desire, 0.0)
      if not (self.supported and self.lead > 0.0 and side):
        if self.side:
          self._end()
        return
      if side != self.side:
        self._end()
        self.side = side
      v, action = float(v_ego), model.action
      ask = float(action.desiredCurvature) * side
      if not (math.isfinite(ask) and math.isfinite(v)):
        return self._end()
      self._asks.append(ask)
      self.add += min(DT / SMOOTH_S, 1.0) * (self._wanted(model, ask, v, sm) - self.add)
      if not math.isfinite(self.add):
        return self._end()
      if self.pressed >= PRESSED_FRAMES or not sm["carControl"].latActive:
        self.add = 0.0                # at once
      if self.add > 1e-4:
        self.frames += 1
        self.peak = max(self.peak, self.add)
        action.desiredCurvature = float(side * (ask + self.add))
    except (KeyError, AttributeError, TypeError, ValueError, IndexError, OverflowError):
      self._end()


# --- Galaxy's row (feature_settings_owner: TORQUE page row, and its apply for KEY) ---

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
  current = lead_setting()
  return (FeatureRow(KEY, LABEL, label(current), str(current).encode(), tuple(LEADS),
                     available=bool(configurable and owner.authority("torque")), default_value="Off",
                     vehicle_fingerprint=owner.vehicle_fingerprint(), capability=capability,
                     reason=REASON if configurable else "Unavailable with the current vehicle or feature settings"),)


def apply(owner, request) -> bool:
  current = rows(owner, owner.authority("preferences"))
  if (not current or request.key != KEY or request.value not in LEADS or not current[0].available or
      request.expected != current[0].source or request.vehicle_fingerprint != owner.vehicle_fingerprint() or
      request.capability != current[0].capability or request.related_source is not None or request.dependencies or
      request.display_unit or request.direction):
    return False
  value = LEADS[request.value]
  try:
    if value == 0.0:
      if os.path.exists(SETTING):
        os.unlink(SETTING)
    else:
      os.makedirs(os.path.dirname(SETTING), exist_ok=True)
      with open(SETTING + ".tmp", "w") as f:
        f.write(f"{value}\n")
      os.replace(SETTING + ".tmp", SETTING)
  except OSError:
    return False
  return lead_setting() == value
