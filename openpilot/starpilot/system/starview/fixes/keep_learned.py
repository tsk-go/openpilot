"""Fork fix 10 (CLAUDE.md "Fork fixes"): an update threw away everything the van had learned about its steering.

The steering learners (paramsd: steer ratio and offset; lagd: the delay; torqued: force per sideways acceleration, 12,000
points) load their saved values only when CarParamsPrevRoute says the last drive was in the same car. That record is a
whole CarParams, and StarPilot (schema_cache, state_migration) puts it aside at the first start after any update that
adds or removes a field of CarParams for whatever car. The learned values themselves were still good, but with no last car
to compare with the learners started from zero: Nov 24, Nov 29, Dec 19 and Dec 20. On the 4th-gen Sienna zero means a
steer ratio of 17.8, where the van's own is 15.6: it steers 14 % more than asked until it is learned again, over days.

- `previous`: card's hook where it writes that record (before it publishes CarParams, which the learners wait for). With no
  record left, ours says which car it was: a small note (car, force factor and friction - all that the learners compare),
  no CarParams. The same car: the record is made from today's CarParams with the note's factor and friction. Another car or
  no note: as upstream.
- `starting_ratio`: paramsd's hook: with nothing learned at all, the 4th-gen Sienna starts from its measured ratio. Only the
  learner's start: CarParams and its limits are not touched.
"""
import json
import math
import os

from openpilot.common.swaglog import cloudlog

NOTE = "/data/starview/last_car.json"
MEASURED_RATIO = {"TOYOTA_SIENNA_4TH_GEN": 15.6}


def _identity(cp) -> dict:
  torque = cp.lateralTuning.torque if cp.lateralTuning.which() == "torque" else None
  return {"car": str(cp.carFingerprint), "torque": None if torque is None else [float(torque.latAccelFactor), float(torque.friction)]}


def _read() -> dict | None:
  try:
    with open(NOTE) as f:
      note = json.load(f)
    torque = note["torque"]
    if torque is not None and (len(torque) != 2 or not all(math.isfinite(float(x)) for x in torque)):
      return None
    return {"car": str(note["car"]), "torque": None if torque is None else [float(x) for x in torque]}
  except (OSError, ValueError, KeyError, TypeError):
    return None


def _write(note: dict) -> None:
  try:
    os.makedirs(os.path.dirname(NOTE), exist_ok=True)
    with open(NOTE + ".new", "w") as f:
      json.dump(note, f)
    os.replace(NOTE + ".new", NOTE)
  except OSError:
    pass


def previous(cp, saved: bytes | None) -> bytes | None:
  """card's hook: `saved` is the last drive's CarParams, None when an update put it aside. Returns what to record."""
  if cp is None:   # the Ioniq 6 saves it before there is a CP
    return saved
  try:
    now = _identity(cp)
    last = _read()
    if last != now:
      _write(now)
    if saved is not None or last is None or last["car"] != now["car"] or (last["torque"] is None) != (now["torque"] is None):
      return saved
    record = cp.as_reader().as_builder() if hasattr(cp, "as_reader") else cp.as_builder()
    if last["torque"] is not None:
      record.lateralTuning.torque.latAccelFactor, record.lateralTuning.torque.friction = last["torque"]
    cloudlog.event("starview.keep_learned", car=last["car"])
    return record.to_bytes()
  except Exception:   # never in the way of the car starting
    cloudlog.exception("starview.keep_learned")
    return saved


def starting_ratio(cp, ratio: float) -> float:
  """paramsd's hook, before it looks for a saved value."""
  return MEASURED_RATIO.get(str(cp.carFingerprint), ratio)
