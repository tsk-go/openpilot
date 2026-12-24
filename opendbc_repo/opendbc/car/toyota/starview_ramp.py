"""StarView: the 4th-gen Sienna's steering force builds faster at low speed (patch 126, Dec 24).

The owner, after 81 of his slow turns showed openpilot still building up the force in 53 % of the time the wheel was
behind (its 15 a frame: 1.5 s from 0 to 2250): "I will do 1 and 2 but a bit higher 20 to 25 mph" - 2 being a faster
ramp at low speed only, with the panda checking the speed. So on the flashed Sienna, with his switch on:

- 25 a frame up to 20 mph, back down to upstream's 15 by 25 mph (a straight line between). 25 is what openpilot already
  uses to take force away on this van. The EPS (8965B4509100) faults on a step above about 50 a message and passes about
  31 a frame by its own limit. 0 -> 2250 takes 0.9 s instead of 1.5 s.
- Everything else stays: 25 down, the 350 allowance over the EPS's measured torque, the 2250 / 1500 cap and its
  fallback (starview_eps.Limits, wrapped here - not changed), the request cut for the EPS's fast-steering check.
- The panda's own ceiling: toyota_starview.h - 25 a frame (750 in 250 ms) only while its own wheel speeds are at or
  under 12.5 m/s (28 mph), upstream's 15 (450) above. openpilot is back at 15 well before that, so the panda never sees
  a step it refuses when the van speeds up.
- Fallback: a temporary steering fault within FAULT_FRAMES of a step above 15, with the wheel under FAULT_RATE_DEG (so
  not the EPS's fast-steering check), ends it for the drive, switches it off and leaves a note for Galaxy's row.

Default OFF: On is the file /data/starview/fast_ramp_on, written by Galaxy's Driving controls row
(starview/fast_ramp.py; parked only) and read once when card starts, like the limit itself. Nothing of it goes into
CarParams (Toyota AOL refuses what it doesn't know).
"""
import json
import os
import threading
import time

from opendbc.car.toyota import starview_eps

FAST = 25                                    # a frame, up to FULL_SPEED
FULL_SPEED = 20 * 0.44704                    # m/s
NORMAL_SPEED = 25 * 0.44704                  # upstream's own ramp from here
ON_FILE = "/data/starview/fast_ramp_on"
FAULT_NOTE = "/data/starview/fast_ramp_fault.json"
FAULT_FRAMES = starview_eps.FAULT_FRAMES
FAULT_RATE_DEG = starview_eps.FAULT_RATE_DEG


def switched_on(path: str | None = None) -> bool:
  return os.path.exists(path or ON_FILE)


def switch(on: bool) -> bool:
  try:
    if on:
      os.makedirs(os.path.dirname(ON_FILE), exist_ok=True)
      with open(ON_FILE + ".tmp", "w") as f:
        f.write("on\n")
      os.replace(ON_FILE + ".tmp", ON_FILE)
    elif os.path.exists(ON_FILE):
      os.unlink(ON_FILE)
  except OSError:
    return False
  return switched_on() == on


def enabled(CP) -> bool:
  """This drive: the switch, on the 4th-gen Sienna with torque steering. Read when card starts."""
  try:
    return str(CP.brand) == "toyota" and starview_eps.supported(CP) and switched_on()
  except Exception:
    return False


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
  switch(False)
  try:
    with open(FAULT_NOTE + ".tmp", "w") as f:
      json.dump(note, f)
    os.replace(FAULT_NOTE + ".tmp", FAULT_NOTE)
  except OSError:
    pass


def step_up(speed: float | None, normal: int) -> int:
  """How much the force may grow this frame: FAST up to 20 mph, `normal` from 25 mph or without a speed."""
  if speed is None or not 0.0 <= speed < NORMAL_SPEED:
    return normal
  share = min((NORMAL_SPEED - speed) / (NORMAL_SPEED - FULL_SPEED), 1.0)
  return max(normal, int(normal + (FAST - normal) * share))


class Limits:
  """starview_eps.Limits with STEER_DELTA_UP by speed. Everything else is the wrapped limits' own."""

  def __init__(self, CP, limits):
    self._limits = limits
    self.fast = enabled(CP)
    self.speed = None                        # the last frame's; None = not known yet
    self.last = 0
    self.frames_since_fast = FAULT_FRAMES + 1
    self.fault_was = False

  def __getattr__(self, name):
    return getattr(self._limits, name)

  @property
  def STEER_DELTA_UP(self):
    normal = self._limits.STEER_DELTA_UP
    return step_up(self.speed, normal) if self.fast else normal

  def note(self, CS, apply_torque: int) -> None:
    """Every frame, after the command is decided (upstream's place for starview_eps's own note, called from here too)."""
    self._limits.note(CS, apply_torque)
    if not self.fast:
      return
    out = CS.out
    self.speed = max(float(out.vEgo), float(out.vEgoRaw))
    self.frames_since_fast += 1
    grown = abs(apply_torque) - (abs(self.last) if apply_torque * self.last > 0 else 0)
    if grown > self._limits.STEER_DELTA_UP:
      self.frames_since_fast = 0
    self.last = int(apply_torque)
    fault_starts = bool(out.steerFaultTemporary) and not self.fault_was
    self.fault_was = bool(out.steerFaultTemporary)
    if not fault_starts or abs(out.steeringRateDeg) >= FAULT_RATE_DEG or self.frames_since_fast > FAULT_FRAMES:
      return
    self.fast = False
    note = {"time": time.time(), "command": int(apply_torque), "speed_mps": round(float(out.vEgo), 2),
            "rate_deg_s": round(float(out.steeringRateDeg), 1)}
    try:
      from opendbc.car.carlog import carlog
      carlog.error(f"starview_ramp: steering fault while the force built faster, back to normal: {note}")
    except Exception:
      pass
    threading.Thread(target=_fall_back, args=(note,), name="starview-ramp-fallback", daemon=True).start()
