"""The USB hub's pull on the comma's battery reading while the car is off (patch 84, Nov 29).

With the car off the hub runs on the comma's USB-C port, so its current (the tablet charging, the radio dongle, the RTK
receiver, the Pico: about 1 A at 12 V) also flows through the wiring between the car battery and the comma, and the
comma reads the battery that much lower. The owner's comma, parked (Nov 29): hub off 12.55 V at 0.17 A, hub on 11.78 V at
1.14 A - about 0.8 ohm of wiring, 0.77 V. That put the reading under the hub's own 12.0 V line (the hub went off a minute
after parking instead of the 5 min set) and under the comma's own 11.8 V shutdown, with the battery at 12.5 V.

So the hub's battery rule (hub_power.py) and the comma's own low-voltage shutdown (power_monitoring, through one hook line
in hardwared.py) judge the reading the comma would have without the hub:
  reading + ohm x (current - the comma's own current with the hub off), at most MAX_LIFT_MV more.
The panda measures both (comma four: cuatro's voltage and current ADCs, in pandaStates and peripheralState). ohm and the
comma's own current are learned each time starviewd switches the hub off with the car off (the readings just before and
3-8 s after: `Learner`) and published in RAM (STATE) only while the hub is on with the car off. Nothing learned yet, the
hub off, the car on, starviewd not running or the file older than STALE_S: the reading as it is (upstream's behaviour).
A panda that doesn't measure its current (comma 3 / 3X: 0 mA) never learns anything.
Standard library only: hardwared imports it.
"""
import json
import os
import time

STATE = "/dev/shm/starview_hub_drop.json"    # {"ohm", "base_ma", "mono"} while the hub is on with the car off
LEARNED = "/data/starview/hub_drop.json"     # {"ohm", "base_ma", "n", "at"}
STALE_S = 15.0
READ_EVERY_S = 2.0
MAX_LIFT_MV = 1000          # never more than 1 V added
MAX_OHM = 1.5
MIN_STEP_MA = 300           # a switch that changes the current less than this teaches nothing
BEFORE_S = 4.0              # readings averaged before the switch
AFTER_FROM_S, AFTER_TO_S = 3.0, 8.0   # and after it, once the reading has settled


def lift(ma, ohm, base_ma) -> float:
  """mV the hub's current takes off the reading (0 when anything is unknown)."""
  try:
    if ma is None or ohm is None or base_ma is None or not 0 < float(ohm):
      return 0.0
    return min(float(MAX_LIFT_MV), min(float(ohm), MAX_OHM) * max(0.0, float(ma) - float(base_ma)))
  except (TypeError, ValueError):
    return 0.0


class Learner:
  """The wiring's resistance from the hub's own switch-offs with the car off: (V after - V before) / (I before - I after)."""

  def __init__(self, path: str = LEARNED, wall=time.time):  # noqa: TID251  wall: when it was learned
    self.path = path
    self.wall = wall
    self.samples = []          # (mono, mv, ma), the last few seconds
    self.pending = None        # (mono switched off, mv before, ma before)
    self.ohm, self.base_ma, self.n = self._load()

  def _load(self):
    try:
      with open(self.path) as f:
        d = json.load(f)
      ohm, base = float(d["ohm"]), float(d["base_ma"])
      if 0 < ohm <= MAX_OHM and 0 <= base < 5000:
        return ohm, base, int(d.get("n", 1))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
      pass
    return None, None, 0

  def _save(self):
    try:
      os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
      tmp = self.path + ".tmp"
      with open(tmp, "w") as f:
        json.dump({"ohm": round(self.ohm, 4), "base_ma": round(self.base_ma), "n": self.n, "at": self.wall()}, f)
      os.replace(tmp, self.path)
    except OSError:
      pass

  def _mean(self, a: float, b: float):
    s = [x for x in self.samples if a <= x[0] <= b]
    if len(s) < 3:
      return None
    return sum(x[1] for x in s) / len(s), sum(x[2] for x in s) / len(s)

  def sample(self, now: float, mv, ma):
    """One raw reading. Returns what it learned when a switch-off's readings are in, else None."""
    if mv is not None and ma is not None and mv >= 5000:
      self.samples.append((now, float(mv), float(ma)))
    cut = now - (BEFORE_S + AFTER_TO_S + 2.0)
    while self.samples and self.samples[0][0] < cut:
      self.samples.pop(0)
    return self._finish(now)

  def switched_off(self, now: float):
    before = self._mean(now - BEFORE_S, now)
    self.pending = None if before is None else (now, before[0], before[1])

  def cancel(self):
    """The hub came back on (the car started) before the readings after the switch-off were in."""
    self.pending = None

  def _finish(self, now: float):
    if self.pending is None or now - self.pending[0] < AFTER_TO_S:
      return None
    t0, mv_on, ma_on = self.pending
    self.pending = None
    after = self._mean(t0 + AFTER_FROM_S, t0 + AFTER_TO_S)
    if after is None:
      return None
    mv_off, ma_off = after
    step = ma_on - ma_off
    if step < MIN_STEP_MA:
      return None
    ohm = (mv_off - mv_on) / step
    if not 0 < ohm <= MAX_OHM:
      return None
    self.ohm = ohm if self.ohm is None else 0.5 * self.ohm + 0.5 * ohm
    self.base_ma = ma_off
    self.n += 1
    self._save()
    return {"ohm": ohm, "mv_on": mv_on, "ma_on": ma_on, "mv_off": mv_off, "ma_off": ma_off}


def publish(path: str, ohm: float, base_ma: float, mono: float):
  tmp = path + ".tmp"
  with open(tmp, "w") as f:
    json.dump({"ohm": ohm, "base_ma": base_ma, "mono": mono}, f)
  os.replace(tmp, path)


def unpublish(path: str):
  try:
    os.remove(path)
  except FileNotFoundError:
    pass


class Reader:
  """hardwared's side: the reading without the hub, from STATE (re-read at most every READ_EVERY_S). Never raises."""

  def __init__(self, path: str = STATE, clock=time.monotonic):
    self.path = path
    self.clock = clock
    self._read_at = None
    self._val = None

  def resting(self, mv, ma):
    if mv is None:
      return mv
    try:
      now = self.clock()
      if self._read_at is None or not 0 <= now - self._read_at < READ_EVERY_S:
        self._read_at = now
        self._val = None
        with open(self.path) as f:
          d = json.load(f)
        self._val = (float(d["ohm"]), float(d["base_ma"]), float(d["mono"]))
      if self._val is None:
        return mv
      ohm, base_ma, mono = self._val
      if not 0 <= now - mono <= STALE_S:
        return mv
      return int(round(mv + lift(ma, ohm, base_ma)))
    except Exception:
      return mv


_reader = Reader()


def resting(mv, ma):
  """The battery reading (mV) the comma would have without the hub - the reading itself unless starviewd says the hub is
  on with the car off and how much it pulls the reading down."""
  return _reader.resting(mv, ma)
