"""StarView: the 4th-gen Sienna's flashed EPS takes a steering command up to 2250 (stock 1500).

The van's EPS (8965B4509100) was flashed with both of its LKA caps raised from 1500 - to 2000 first (Dec 13), then to
2250 (the same evening): the command clamp with its over-limit fault, and the output clamp. The over-limit fault still
fires, at the new ceiling. This lets openpilot use it, on TOYOTA_SIENNA_4TH_GEN with torque steering only - every other
car keeps 1500:

- The limit (1500 / 1600 / 1800 / 2000 / 2250) is /data/starview/eps_limit, written by Galaxy's Driving controls row
  (starview/eps_limit.py; parked only, used from the next start). No file = 2250. card's CarController and controlsd's
  lateral controller each read it once as they start. CarParams stay upstream's: the limit is never stored there -
  Dec 13 it was, in two spare CarParams.flags bits, and Toyota AOL's checks (starpilot/car/toyota/aol.py refuses any
  flag bit it doesn't know) switched Always On Lateral off. If the two ever read different values (the file changed
  in between), either the car caps lower than the controller asks or the controller asks less: both safe.
- The scale stays 1500 = 1.0 torque, so every tune, learned torque value and Auto Learn record keeps its meaning: the
  lateral controller may go up to limit / 1500 (steer_max, 1.5 at 2250) and the car controller's cap is the limit
  (Limits, in place of CarControllerParams for the torque limiter only). The rate limits (15 up / 25 down a frame) and
  the 350 allowance over the EPS's measured torque are unchanged.
- Fallback: a temporary steering fault within FAULT_FRAMES of a command above one of the EPS's known levels (FALLBACKS:
  2000, the first flash, proven on the road Dec 13; 1500, stock), with the wheel turning under FAULT_RATE_DEG (the
  over-limit fault fires on the command alone; the EPS's fast-steering monitor needs a fast wheel), means the EPS
  isn't taking more than that level - its software isn't what we think (an older flash, a dealer update), or something
  else is off. The cap drops to that level for the rest of the drive, the setting is written back to it and a note for
  Galaxy's row is kept (FAULT_NOTE). The highest level passed within FAULT_FRAMES decides: the command rises at most 15
  a frame, so 1500 -> 2000 takes 34 frames, longer than FAULT_FRAMES - a stock EPS faults before 2000 is reached.
  Choosing a limit again in Galaxy clears the note.
- The panda's own ceiling: opendbc/safety/modes/toyota_starview.h (2250 for SecOC Toyotas in our firmware).
"""
import json
import os
import threading
import time

STOCK = 1500
LIMITS = (STOCK, 1600, 1800, 2000, 2250)
DEFAULT = 2250                               # the owner's choice, Dec 13: the full limit from the first drive
FALLBACKS = (2000, STOCK)                    # levels the EPS is known to take, highest first
SETTING = "/data/starview/eps_limit"
FAULT_NOTE = "/data/starview/eps_limit_fault.json"
FAULT_FRAMES = 20                            # 0.2 s at 100 Hz: the stock EPS faulted within a few frames (Oct 28)
FAULT_RATE_DEG = 90.                         # below openpilot's own 100 deg/s fault avoidance


def supported(CP, candidate=None) -> bool:
  from opendbc.car import structs
  from opendbc.car.toyota.values import CAR, ToyotaFlags
  try:
    return (str(candidate if candidate is not None else CP.carFingerprint) == CAR.TOYOTA_SIENNA_4TH_GEN and
            CP.steerControlType == structs.CarParams.SteerControlType.torque and bool(int(CP.flags) & ToyotaFlags.SECOC))
  except Exception:
    return False


def setting() -> int:
  """The limit chosen in Galaxy: no file = DEFAULT; anything unreadable or not a choice = STOCK."""
  try:
    with open(SETTING) as f:
      value = int(f.read().strip())
  except FileNotFoundError:
    return DEFAULT
  except (OSError, ValueError):
    return STOCK
  return value if value in LIMITS else STOCK


def save(value: int) -> bool:
  if value not in LIMITS:
    return False
  try:
    os.makedirs(os.path.dirname(SETTING), exist_ok=True)
    with open(SETTING + ".tmp", "w") as f:
      f.write(f"{value}\n")
    os.replace(SETTING + ".tmp", SETTING)
  except OSError:
    return False
  return setting() == value


def limit(CP) -> int:
  """This drive's limit: the setting on the 4th-gen Sienna, else 1500. Read when card / controlsd start."""
  try:
    return setting() if str(CP.brand) == "toyota" and supported(CP) else STOCK
  except Exception:
    return STOCK


def steer_max(CP, default: float = 1.0) -> float:
  """LatControl's hook: how far the normalized torque may go (1.0 = 1500)."""
  return default * limit(CP) / STOCK


def fault_note() -> dict | None:
  try:
    with open(FAULT_NOTE) as f:
      note = json.load(f)
    return note if isinstance(note, dict) else None
  except (OSError, ValueError):
    return None


def clear_fault_note() -> None:
  try:
    os.unlink(FAULT_NOTE)
  except OSError:
    pass


def _fall_back(note: dict) -> None:
  try:
    save(note.get("back_to", STOCK))
    with open(FAULT_NOTE + ".tmp", "w") as f:
      json.dump(note, f)
    os.replace(FAULT_NOTE + ".tmp", FAULT_NOTE)
  except OSError:
    pass


class Limits:
  """What the car controller's torque limiter gets in place of CarControllerParams: the same values, with STEER_MAX the
  drive's cap. The params' own STEER_MAX stays 1500 - the scale between normalized torque and the CAN command."""

  def __init__(self, CP, params):
    self._params = params
    self.cap = limit(CP)
    self.frames_since_above = {level: FAULT_FRAMES + 1 for level in FALLBACKS}
    self.fault_was = False
    self.fell_back = False

  def __getattr__(self, name):
    return getattr(self._params, name)

  @property
  def STEER_MAX(self):
    return self.cap

  def note(self, CS, apply_torque: int) -> None:
    """Every frame, after the command is decided: watch for the EPS refusing more than one of its known levels."""
    if self.cap <= STOCK:
      return
    for level in FALLBACKS:
      self.frames_since_above[level] = 0 if abs(apply_torque) > level else self.frames_since_above[level] + 1
    out = CS.out
    fault_starts = bool(out.steerFaultTemporary) and not self.fault_was
    self.fault_was = bool(out.steerFaultTemporary)
    if not fault_starts or abs(out.steeringRateDeg) >= FAULT_RATE_DEG:   # one step back per fault, as it starts
      return
    back_to = next((level for level in FALLBACKS if level < self.cap and self.frames_since_above[level] <= FAULT_FRAMES), None)
    if back_to is None:
      return
    note = {"time": time.time(), "limit": self.cap, "back_to": back_to, "command": int(apply_torque),
            "speed_mps": round(float(out.vEgo), 2), "rate_deg_s": round(float(out.steeringRateDeg), 1)}
    self.cap = back_to
    self.fell_back = True
    try:
      from opendbc.car.carlog import carlog
      carlog.error(f"starview_eps: steering fault above {back_to}, back to {back_to}: {note}")
    except Exception:
      pass
    threading.Thread(target=_fall_back, args=(note,), name="starview-eps-fallback", daemon=True).start()
