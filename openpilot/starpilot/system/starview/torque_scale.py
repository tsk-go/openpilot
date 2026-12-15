"""The steering command's full scale for the tablet's torque wheel (fork patch 101, StarView 2.95.0): "epsMax" in the
"i" block, the most this drive's car controller may send.

On the 4th-gen Sienna with its flashed EPS that is the limit chosen in Galaxy, which card reads once as it starts
(opendbc/car/toyota/starview_eps.py - only read from here, never changed); on any other car 1500. While the car is on
the value is the one the drive started with: Galaxy's row applies from the next start, so a change made in Park with
the car on doesn't move it. Only the EPS fallback lowers it mid-drive: card writes the lower setting back and a note
with its time (FAULT_NOTE), and a note from this drive is taken at once. Read at most every 5 s; no CarParams yet (a
comma that never drove) -> 1500.

The tablet's numbers: carOutput.actuatorsOutput.torque x 1500 is the command sent (the scale stays 1500 = 1.0, up to
1.5 at 2250), carControl.actuators.torque x 1500 the one asked for before the rate limits."""
import time

from opendbc.car.toyota import starview_eps

READ_EVERY_S = 5.0


class TorqueScale:
  def __init__(self) -> None:
    self.value = starview_eps.STOCK
    self._t = -1e9
    self._drive: tuple[float, int] | None = None     # (wall time the drive was first seen, the limit it started with)

  def get(self, car_params, started: bool, now: float | None = None, wall: float | None = None) -> int:
    now = time.monotonic() if now is None else now
    if now - self._t < READ_EVERY_S:
      return self.value
    self._t = now
    try:
      cp = car_params()
    except Exception:
      cp = None
    if cp is None:
      return self.value
    try:
      limit = int(starview_eps.limit(cp))
    except Exception:
      limit = starview_eps.STOCK
    if not started:
      self._drive = None
      self.value = limit
      return limit
    if self._drive is None:
      self._drive = (time.time() if wall is None else wall, limit)   # noqa: TID251 - the fault note's time is wall time
    since, at_start = self._drive
    self.value = min(at_start, self._fell_back_to(since) or at_start)
    return self.value

  @staticmethod
  def _fell_back_to(since: float) -> int | None:
    """The level the EPS fallback went to on this drive (its note's time after the drive began, give or take a read)."""
    note = starview_eps.fault_note()
    if note is None:
      return None
    try:
      back_to, when = int(note.get("back_to", starview_eps.STOCK)), float(note["time"])
    except (KeyError, TypeError, ValueError):
      return None
    if back_to not in starview_eps.LIMITS or when < since - READ_EVERY_S - 1.0:
      return None
    return back_to


def for_hub(hub) -> int:
  """starviewd's "i" block: the hub's TorqueScale (a hub built without one, as some tests do, gets 1500)."""
  keeper, ops = getattr(hub, "torque_scale", None), getattr(hub, "ops", None)
  if keeper is None or ops is None:
    return starview_eps.STOCK
  return keeper.get(ops.car_params, bool(getattr(hub, "started", False)))
