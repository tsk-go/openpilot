"""Automatic wipers (fork patches 98 - 100, 104 and 128, CLAUDE.md "Fork history" 58 and 73).

The comma's road camera sits inside the wipers' sweep (owner's van, Dec 14). Two things it can see:
- the blade crossing: a part of the picture dims for a few frames as the blade passes (10 - 50 % in daylight, 3 - 10 %
  at night), parked or driving - so it knows when the wipers run and how fast (the Sienna: Lo one wipe every 1.47 s, Hi
  every 1.0 s; a single wipe is one Lo cycle), and when the driver wipes. BladeWatch.
- new drops landing while the van stands still: each changes the picture's detail where it lands and stays put
  (patch 100: in daylight drops don't blur the picture, so patch 98's sharpness measure read heavy rain as dry).
  DropMeter. Driving, the scene changes everywhere and drops can't be told from it.

While openpilot is started, starviewd runs this file as its own process (nice 10, on the little cores like the
speed-sign reader). Modes (the tablet's wipers widget, /data/starview/auto_wipers.json):
- "auto": wipes, through patch 97's wipe requests in a file of their own (card's car_doors.py). Controller: times how
  fast the glass gets wet at stops, wipes at the wipe point standing still and on that timing driving (faster the
  faster the van goes): single wipes up to 45 s apart, Lo, Hi. The driver's stalk wins and teaches it the pace.
- "watch": the same, without sending anything: logs what it would do. Never wipes.
- "off": not running. The old /data/starview/auto_wipers file saying "off" still stops it.
The wiper stalk switches it too (patch 128, 4th-gen Sienna: opendbc/car/toyota/starview_stalk.py reads its position,
card writes STALK_PATH): on its first click (INT) Auto is on, whatever the tablet says - unless the tablet's mode was
picked after the stalk went there: the last one touched wins. There the van also wipes on its own timer; Auto counts
those wipes and adds what the rain needs beyond them. On LO / HI the van wipes and Auto keeps out until the stalk
leaves. OFF, or no stalk position known: the tablet's mode, as before.
The widget reads /dev/shm/starview_wipers.json (status, once a second and on every change) through starviewd. Logs:
/data/starview/wipers/ (one line a second, no GPS, no pictures).

Cost: per frame (20 Hz) the mean of 5 parts of a 1/8-size copy of the picture's brightness; every 3rd frame a 1/4-size
copy kept for a second, and while standing still twice a second a few box filters over it.
"""
import json
import math
import os
import sys
import time
from collections import deque

import numpy as np

MODE_PATH = "/data/starview/auto_wipers"            # patch 98's switch: "off" still wins
SETTINGS_PATH = "/data/starview/auto_wipers.json"
STATUS_PATH = "/dev/shm/starview_wipers.json"
WIPER_REQUEST = "/dev/shm/starview_wiper_request"   # card's car_doors.py reads these two
WIPER_RESULT = "/dev/shm/starview_wiper_result"
STALK_PATH = "/dev/shm/starview_wiper_stalk"        # card's car_doors.py: the stalk's position (patch 128)
PICK_PATH = "/dev/shm/starview_wiper_pick"          # when the tablet last picked a mode (starviewd)
STALK_AUTO, STALK_RUNS = "int", ("lo", "hi")       # the first click = Auto; the van wipes nonstop
MODES = ("off", "watch", "auto")
LOG_DIR = "/data/starview/wipers"
LOG_CAP_BYTES = 30 * 1024 * 1024
STATE_PATH = "/data/starview/wipers/state.json"    # the rain rate, for the next drive (within 20 min)
GLASS_EVERY = 3          # frames between drop samples (20 Hz camera: ~7x a second)
WET_MARK = 0.25          # the widget draws the sensitivity's target here on its wetness bar (span 0 - 0.5)
DEFAULTS = {"mode": "watch", "sens": 5, "rear": 4, "stopSlow": True, "hwyFast": True, "max": "hi", "tap": True}
REAR_CHOICES = (0, 2, 4, 6)


def load_settings(path: str | None = None) -> dict:
  """The widget's settings, each one checked; anything missing or wrong is the default."""
  out = dict(DEFAULTS)
  try:
    with open(path or SETTINGS_PATH) as f:
      saved = json.load(f)
  except (OSError, ValueError):
    return out
  if not isinstance(saved, dict):
    return out
  for key, value in _valid(saved).items():
    out[key] = value
  return out


def _valid(new: dict) -> dict:
  ok = {}
  if new.get("mode") in MODES:
    ok["mode"] = new["mode"]
  sens = new.get("sens")
  if isinstance(sens, (int, float)) and not isinstance(sens, bool) and 1 <= sens <= 10:
    ok["sens"] = int(round(sens))
  if new.get("rear") in REAR_CHOICES and not isinstance(new.get("rear"), bool):
    ok["rear"] = int(new["rear"])
  for key in ("stopSlow", "hwyFast", "tap"):
    if isinstance(new.get(key), bool):
      ok[key] = new[key]
  if new.get("max") in ("lo", "hi"):
    ok["max"] = new["max"]
  return ok


def save_settings(new: dict, path: str | None = None) -> dict:
  """Merges the valid fields of `new` into the saved settings; ValueError when nothing in it is valid."""
  if not isinstance(new, dict):
    raise ValueError("bad settings")
  changes = _valid(new)
  if not changes:
    raise ValueError("nothing to change")
  out = load_settings(path)
  out.update(changes)
  path = path or SETTINGS_PATH
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path + ".tmp", "w") as f:
    json.dump(out, f)
  os.replace(path + ".tmp", path)
  return out


def mode_picked(path: str | None = None) -> None:
  """The tablet picked a mode: it counts against the stalk until the stalk moves. RAM only, on the monotonic clock like
  the stalk's own time, so a clock set mid-drive changes nothing and a reboot forgets it."""
  _write_status({"t": time.monotonic()}, path or PICK_PATH)


def _picked_at(path: str | None = None) -> float:
  try:
    with open(path or PICK_PATH) as f:
      return float(json.load(f)["t"])
  except (OSError, ValueError, KeyError, TypeError):
    return -math.inf


def read_stalk(path: str | None = None) -> tuple[str | None, float]:
  """(the wiper stalk's position, when it got there on the monotonic clock), (None, 0) when it isn't known."""
  try:
    with open(path or STALK_PATH) as f:
      s = json.load(f)
    pos, when = s["pos"], float(s["at"])
  except (OSError, ValueError, KeyError, TypeError):
    return None, 0.0
  return (pos, when) if pos in ("off", STALK_AUTO, *STALK_RUNS) else (None, 0.0)


def effective(settings: dict, stalk: tuple[str | None, float], picked: float = -math.inf) -> dict:
  """The settings as they apply with the stalk where it is: Auto on its first click, unless the tablet's mode was
  picked since; `stalk` in it says where the stalk is."""
  pos, when = stalk
  out = dict(settings, stalk=pos)
  if pos == STALK_AUTO and picked <= when:
    out["mode"] = "auto"
  return out


def mode(path: str | None = None, settings_path: str | None = None, stalk_path: str | None = None) -> str:
  try:
    with open(path or MODE_PATH) as f:
      if f.read().strip() == "off":
        return "off"
  except OSError:
    pass
  return effective(load_settings(settings_path), read_stalk(stalk_path), _picked_at())["mode"]


def read_status(path: str | None = None, max_age: float = 3.0) -> dict | None:
  """The watcher's last status, or None when it is older than max_age (the watcher isn't running)."""
  try:
    with open(path or STATUS_PATH) as f:
      st = json.load(f)
  except (OSError, ValueError):
    return None
  if not isinstance(st, dict) or abs(time.time() - float(st.get("t", 0))) > max_age:  # noqa: TID251  wall clock
    return None
  return st


def region_means(y) -> np.ndarray:
  """Mean brightness of the picture's top half, bottom half, left / middle / right thirds."""
  h, w = y.shape
  return np.array((y[:h // 2].mean(), y[h // 2:].mean(), y[:, :w // 3].mean(), y[:, w // 3:2 * w // 3].mean(),
                   y[:, 2 * w // 3:].mean()), dtype=np.float64)


class BladeWatch:
  """The wiper blade crossing the camera, from region_means at the camera's rate. A part of the picture more than DIP
  under its own median of 5 frames is a crossing; crossings less than BURST_GAP_S apart are one pass of the blade. The
  blade comes up from below and goes back down: a pass that starts at the bottom is a wipe going up - a new wipe (at
  most one per SAME_WIPE_S; Hi is one a second) - and one that starts at the top is the same blade coming back.
  CLEAR_S of quiet after the last crossing and the glass has just been wiped. Seen on the owner's van, Dec 14: Lo up
  and down 0.6 s apart, single wipes 0.75 s. feed() answers 2 frames late (the median needs them), a wipe at the end
  of its upward pass.
  Only a strong pass is the blade (Dec 15 rain drive): the blade dims the picture for 3 - 7 frames, by 10 - 50 % in
  daylight and 3 - 10 % at night; under an elevated railway the beams' shadows passing overhead dimmed a part 2 - 5 %
  for a frame or two and were taken for the driver's stalk four times, and parked at night a car's lights moving
  dimmed one for two frames. A pass shorter than STRONG is ignored: no wipe, no "clear". The second pass of a wipe
  (the way back) can be a frame shorter at night: PARTNER is enough to pair with a strong one."""
  DIP = 0.02
  BURST_GAP_S = 0.25
  SAME_WIPE_S = 0.7
  CLEAR_S = 0.5
  DARK = 3.0             # a part this dark (0-255) can't show a crossing
  TOP, BOTTOM = 0, 1
  STRONG = (3, 0.03)       # (frames, dip): a pass at least this long and this deep is the blade
  PARTNER = (2, 0.03)
  PAIR_S = (0.35, 1.2)   # a wipe's second pass (the way back, or Hi's next wipe) follows this long after its first

  def __init__(self):
    self.win = deque(maxlen=5)
    self.burst = []            # (t, h) of the pass under way
    self.wipe_t = None
    self.last_cross = None     # the last frame of a strong pass
    self.open = False
    self.strong_open = False   # a strong pass since the last "clear"
    self.wipes = deque()       # wipe start times, last 60 s
    self.passes = deque()      # strong pass start times, last 10 s
    self.cleared_at = None
    self._seen = None          # the last frame of any pass (weak ones too)

  def _going_up(self, burst) -> bool:
    """The pass starts at the bottom (the blade coming up) rather than at the top (coming back down). Only the first
    frame counts: on Hi the way up and the way back can run into one pass."""
    first = burst[0][1]
    return bool(first[self.BOTTOM] < first[self.TOP])

  @staticmethod
  def _at_least(burst, size) -> bool:
    return len(burst) >= size[0] and -min(float(h.min()) for _, h in burst) >= size[1]

  def _close_burst(self) -> str | None:
    if not self.burst:
      return None
    burst, self.burst = self.burst, []
    t0 = burst[0][0]
    if self._at_least(burst, self.PARTNER):
      self.passes.append(t0)
    if not self._at_least(burst, self.STRONG):
      return None
    up = self._going_up(burst)
    self.last_cross = burst[-1][0]
    self.strong_open = True
    if up and (self.wipe_t is None or t0 - self.wipe_t >= self.SAME_WIPE_S):
      self.wipe_t = t0
      self.wipes.append(t0)
      return "wipe"
    return None

  def paired(self, t0: float) -> bool:
    """Another pass followed the one that started at t0 the way a wipe's way back (or Hi's next wipe) does."""
    return any(self.PAIR_S[0] <= p - t0 <= self.PAIR_S[1] for p in self.passes)

  def feed(self, t: float, means) -> str | None:
    """"wipe" once a wipe's upward pass is over, "clear" once the blade is gone again, else None."""
    self.win.append((t, np.asarray(means, dtype=np.float64)))
    if len(self.win) < 5:
      return None
    tm, m = self.win[2]
    med = np.median(np.array([x for _, x in self.win]), axis=0)
    ok = med > self.DARK
    h = np.where(ok, m / np.where(ok, med, 1.0) - 1.0, 0.0)
    event = None
    if ok.any() and h.min() < -self.DIP:
      if self._seen is not None and tm - self._seen > self.BURST_GAP_S:
        event = self._close_burst()
      self.burst.append((tm, h))
      self._seen = tm
      self.open = True
    elif self.open:
      if self.burst and tm - self._seen > self.BURST_GAP_S:
        event = self._close_burst()
      elif not self.burst and tm - self._seen >= self.CLEAR_S:
        self.open = False
        if self.strong_open:
          self.strong_open = False
          self.cleared_at = tm
          event = "clear"
    while self.wipes and self.wipes[0] < tm - 60:
      self.wipes.popleft()
    while self.passes and self.passes[0] < tm - 10:
      self.passes.popleft()
    return event

  def per_minute(self, now: float, span: float = 30.0) -> float:
    """Wipes a minute from the middle gap between the wipes of the last `span` seconds (a missed one doubles a gap,
    it doesn't move the middle); 0 with fewer than 3 wipes or the last one more than 3 gaps ago."""
    recent = [w for w in self.wipes if w >= now - span]
    if len(recent) < 3:
      return 0.0
    gap = float(np.median(np.diff(recent)))
    if gap <= 0 or now - recent[-1] > 3 * gap + self.SAME_WIPE_S:
      return 0.0
    return 60.0 / gap

  def recent(self, now: float, within: float) -> bool:
    return self.last_cross is not None and now - self.last_cross <= within


def correlation(a: np.ndarray, b: np.ndarray) -> float | None:
  """Pearson correlation of two pixel lists (None with too few or a flat one)."""
  if a.size < 100:
    return None
  a = a - a.mean()
  b = b - b.mean()
  d = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
  return float((a * b).sum()) / d if d > 0 else None


def box(f: np.ndarray, r: int) -> np.ndarray:
  """Mean over a (2r+1) x (2r+1) square around each pixel (fewer at the edges), the size of the picture."""
  h, w = f.shape
  c = np.zeros((h + 1, w))
  np.cumsum(f, axis=0, out=c[1:])
  y0, y1 = np.clip(np.arange(h) - r, 0, h), np.clip(np.arange(h) + r + 1, 0, h)
  v = c[y1] - c[y0]
  c2 = np.zeros((h, w + 1))
  np.cumsum(v, axis=1, out=c2[:, 1:])
  x0, x1 = np.clip(np.arange(w) - r, 0, w), np.clip(np.arange(w) + r + 1, 0, w)
  return (c2[:, x1] - c2[:, x0]) / ((y1 - y0)[:, None] * (x1 - x0)[None, :])


class DropMeter:
  """New drops on the glass, read while the van stands still (patch 100, after the Dec 15 morning rain drive).
  In daylight a drop is a soft light blob that leaves the picture as sharp as it was - the first sharpness measure read
  heavy rain as dry for minutes - but each new drop changes the picture's detail where it lands and stays put. So: a
  mean of the last second of pictures (N samples, every GLASS_EVERY frame); when the blade has just cleared the glass,
  or once the van has stood still SETTLE_S, that mean is the reference; W is the share of the picture's steady, lit
  pixels whose drop-scale detail (a 3 px box against an 11 px one, at about 480 x 300) moved more than BP from the
  reference's. Pixels that changed within the last second (traffic), whose brightness moved a lot, or that sit in a
  solid patch of change (a car that pulled away or parked beside) don't count: drops change the picture in scattered
  spots. A reference is only taken from a still picture (the van can creep for a moment after its speed reads 0).
  Rain adds about the same every half second; a car that came or went, the blade's film settling right after a wipe,
  or the van's last creep add a lot at once and then nothing (Dec 15: flat stretches at 0.1 - 0.13 with no drops). So
  W adds up the reading-to-reading steps, each at most STEP_CAP x their median (at least MIN_STEP): steady growth
  counts in full, a lone jump hardly at all. Two separate seconds of the same still picture already differ by 0.02 -
  0.05 (the camera's noise), so the meter zeroes itself once its second has no picture in common with the reference
  (ZERO_S) - the median of the readings over the next ZERO_SPAN_S - and counts from there. Moving, the whole scene
  changes and there is no reading.
  The van creeping (patch 104, the Dec 15 11:20 drive): its speed reads 0 below ~0.3 m/s, and as the traffic ahead moves
  the van often inches forward first. The whole picture then shifts a little and the detail changes everywhere at once -
  W jumped 0.03 - 0.07 within a second at six stops, all just before the van pulled away or inched up, and one of them
  set the rate 2.4 x too high: Hi for three minutes in light rain. Drops leave the picture's structure where it was, a
  creep doesn't: each reading also takes the correlation of its detail with the reference's (`corr`, 0.95 - 0.98 on a
  still picture, falling ~0.005 a second as drops land). A fall of MOVED_CORR in one reading, or MOVED_DCORR with a
  jump of MOVED_W, is the picture moving: the meter takes a new reference and counts on from the water it had before
  that reading (`carry`), its age still from the first zero, so the creep adds nothing and the timing goes on. On the
  morning drive's rain at stops neither rule fired except just before the van moved.
  reading: (W, seconds since the zero, "wipe" | "stop") at most every EVERY_S, or None."""
  N = 7
  BP, SD, LP = 3.0, 6.0, 12.0
  DENSE = 0.5              # changes this dense over a 25 px square are a car that came or went, not drops
  LIT = 20.0
  SETTLE_S = 1.0
  STILL_MPS = 0.3
  MIN_STEADY = 0.2         # at least this share of the picture usable, else no reading
  STILL = 0.9              # a reference needs this share of the picture still
  EVERY_S = 0.5
  MIN_AGE_S = 0.5
  STEP_CAP, MIN_STEP, STEP_SAMPLES = 3.0, 0.006, 4
  ZERO_S, ZERO_SPAN_S = 1.2, 1.0
  MOVED_CORR = 0.035       # the detail's correlation with the reference falling this much in one reading: it moved
  MOVED_W, MOVED_DCORR = 0.02, 0.01   # or W up this much in one reading while the correlation falls this much

  def __init__(self):
    self.ring = deque(maxlen=self.N)
    self.ref = None            # (mean brightness, detail, smooth) of the reference second
    self.ref_t = None
    self.ref_kind = None
    self.pending = None        # "wipe" | "stop": collecting a reference
    self.still_since = None
    self.reading = None
    self.steady = None
    self.raw = []              # the readings against this reference, unfiltered (after the zero: from it)
    self.zero = None           # the camera's own noise in a reading of this reference
    self.zero_t = None
    self.corr = None           # the last reading's detail correlation with the reference
    self.carry = 0.0           # water counted before the van crept (a new reference since)
    self.carry_from = None     # (zero time, kind) of the stretch it belongs to
    self.moves = 0             # creeps noticed, for the log
    self._read_t = -math.inf

  def blade(self, event: str | None) -> None:
    if event == "wipe":
      self._drop()
    elif event == "clear" and self.still_since is not None:
      self._drop()
      self.pending = "wipe"
      self.ring.clear()

  def _drop(self) -> None:
    self.ref = self.reading = None
    self.pending = None
    self.corr = None
    self.carry, self.carry_from = 0.0, None

  def _moved(self, t: float) -> None:
    """The picture moved under the reference: count on from what the glass had before this reading."""
    if self.reading is not None:
      self.carry, self.carry_from = self.reading[0], (t - self.reading[1], self.reading[2])
    self.moves += 1
    self.ref = self.reading = self.pending = self.corr = None
    self.still_since = t       # settle again, then a new still second for the reference

  def speed(self, t: float, v_ego: float | None) -> None:
    if v_ego is None or abs(v_ego) > self.STILL_MPS:
      if self.still_since is not None or self.ref is not None or self.pending is not None:
        self._drop()
      self.still_since = None
    elif self.still_since is None:
      self.still_since = t

  def sample(self, t: float, y, blade_open: bool) -> None:
    f = np.asarray(y, dtype=np.float32)
    if self.ring and self.ring[-1].shape != f.shape:
      self.ring.clear()
      self._drop()
    self.ring.append(f)
    if blade_open or self.still_since is None:
      return
    if self.ref is None and self.pending is None and t - self.still_since >= self.SETTLE_S:
      self.pending = "stop"
      self.ring.clear()
      self.ring.append(f)
    if self.pending is not None:
      if len(self.ring) >= self.N:
        a = np.array(self.ring)
        if float((box(a.std(axis=0), 2) < self.SD).mean()) >= self.STILL:
          m = a.mean(axis=0)
          sm = box(m, 5)
          self.ref = (float(m.mean()), box(m, 1) - sm, sm)
          self.ref_t, self.ref_kind, self.pending = t, self.pending, None
          self.raw, self.zero, self.zero_t = [], None, None
      return
    if self.ref is None or len(self.ring) < self.N or t - self._read_t < self.EVERY_S or t - self.ref_t < self.MIN_AGE_S:
      return
    self._read_t = t
    a = np.array(self.ring)
    m = a.mean(axis=0)
    m *= self.ref[0] / max(float(m.mean()), 1.0)
    sm = box(m, 5)
    ok = (box(a.std(axis=0), 2) < self.SD) & (np.abs(sm - self.ref[2]) < self.LP) & (self.ref[2] > self.LIT)
    self.steady = float(ok.mean())
    if self.steady < self.MIN_STEADY:
      self.reading = None
      return
    detail = box(m, 1) - sm
    changed = (np.abs(detail - self.ref[1]) > self.BP) & ok
    changed &= box(changed.astype(np.float32), 12) < self.DENSE
    corr = correlation(detail[ok], self.ref[1][ok])
    age = t - self.ref_t
    if age < self.ZERO_S:
      return
    self.raw.append(float(changed.sum()) / float(ok.sum()))
    if age < self.ZERO_S + self.ZERO_SPAN_S:
      self.corr = corr
      return
    if self.zero is None:
      self.zero = float(np.median(self.raw))
      self.raw = [self.zero]
      self.zero_t = t
    w = self.carry + (self.filtered([r - self.zero for r in self.raw[1:]]) if len(self.raw) > 1 else 0.0)
    if self.reading is not None and self.corr is not None and corr is not None:
      fall = self.corr - corr
      if fall >= self.MOVED_CORR or (fall >= self.MOVED_DCORR and w - self.reading[0] >= self.MOVED_W):
        self._moved(t)
        return
    self.corr = corr
    zero_t, kind = self.carry_from if self.carry_from is not None else (self.zero_t, self.ref_kind)
    self.reading = (w, t - zero_t, kind)

  @classmethod
  def filtered(cls, raw: list) -> float:
    """The water the readings add up to, a lone jump hardly counted."""
    r = np.asarray(raw, dtype=np.float64)
    if len(r) >= 3:                    # a running median of 3 first: one odd reading is noise, not a step
      r = np.concatenate((r[:1], np.median(np.stack((r[:-2], r[1:-1], r[2:])), axis=0), r[-1:]))
    steps = np.diff(np.concatenate(([0.0], r)))
    cap = cls.MIN_STEP
    if len(steps) >= cls.STEP_SAMPLES:
      cap = max(cap, cls.STEP_CAP * float(np.median(np.abs(steps))))
    return max(0.0, float(np.clip(steps, -cap, cap).sum()))


class Controller:
  """Auto mode (patch 100, after the Dec 15 morning rain drive, where the first controller sat idle for minutes in
  steady rain and climbed too slowly): how fast the glass gets wet, then wipes to match - the way a rain sensor works.
  - rate: how fast the glass gets wet, timed at stops the way a rain sensor does: when a reading reaches the wipe point,
    (W - NOISE) over the time it took; a stretch that ends first (driving off, a wipe not for it) says the same with
    what it got to, once it is LONG_S long or clearly over the noise. Each one moves the rate half the way; the first
    one sets it, and one timing raises it at most RISE_MAX x (patch 104: a single misread stop - the van creeping -
    set it 2.4 x too high and ran Hi for three minutes in light rain; real rain getting heavier shows at every wipe, so
    a few stops reach it). Driving there is no reading: the rate holds, faded with a FADE_S half-life, and counts more
    drops the faster the van goes (x 1 + v / RAIN_MPS, "faster on the highway").
  - the sensitivity is how much new water to let gather: TARGETS (W); "slower when stopped" lets STOP_MORE x that
    gather standing still.
  - standing still with a reading: a wipe as soon as W reaches the target (scheduled ones wait METER_S for the meter
    to read the glass after a wipe or a stop). Otherwise every target / rate seconds:
    under HI_S Hi, under LO_S Lo (in BLOCK_S holds), else single wipes that far apart; over MAX_S no rain (idle).
  - idle: the first reading over the target within START_AGE_S (the glass got wet at a stop) starts it, so does the
    driver's stalk.
  - Lo / Hi standing still: after each hold the wipers rest up to PAUSE_S so the glass can show how fast it fills (it
    wipes as soon as it reaches the wipe point, and that time is the new rate). Driving, the holds follow each other.
  - the stalk (a wipe the comma didn't ask for, both its passes seen): hands off until BACKOFF_S after the driver's
    last wipe, then at least the driver's pace - their gap between wipes, or with a single wipe the time since ours.
    A short run (a washer's three wipes and the drip wipe) teaches nothing.
  - the stalk's position, when the car tells it (patch 128, settings["stalk"]): on LO / HI hands off for as long as it
    is there, and BACKOFF_S more when he turns it OFF from there; turned to its first click, Auto goes on at once - with no rate known yet as after one wipe by the driver
    (every ~20 s) - and the van's own timer wipes there are nobody's: they clear the glass like ours do (van_wipe).
  - the car refusing: hands off REFUSED_S; card busy (a door): asked again after RETRY_S. A rear wipe every `rear`
    front wipes."""
  NAMES = ("idle", "single", "single", "single", "single", "lo", "hi")
  LO, HI = 5, 6
  TARGETS = (0.14, 0.12, 0.10, 0.085, 0.07, 0.06, 0.05, 0.04, 0.032, 0.025)   # sensitivity 1 - 10
  STOP_MORE = 1.5
  RAIN_MPS = 10.0          # rain falls ~6 m/s onto a glass raked ~30 deg: driving v adds about v / 10 of it
  FADE_S = 1800.0          # patch 104: 600 s left 30 % after 17 min of steady highway rain (wipes 7 s apart, the glass
                           # wet before each; the owner had raised the sensitivity to the top): 1800 s leaves 68 %
  RISE_MAX = 2.0
  NOISE = 0.005            # what the zeroed meter drifts to with no new drops in a few seconds
  LONG_S, SHORT_S, CLEAR_W = 8.0, 2.5, 0.02
  HI_S, LO_S, MAX_S = 1.3, 2.8, 45.0
  START_AGE_S = 40.0       # from idle, the glass must reach the wipe point within this (slower: drift, not rain)
  BLOCK_S = 10.0
  PAUSE_S = 7.0
  METER_S = 6.0            # standing still, scheduled single wipes wait this long for the meter's first reading
  START_S = 0.5            # a request starts the wipers within ~0.5 s (card looks 4x a second, then the session)
  OWN_S = 2.5              # wipes seen until this long after one of ours ends are ours
  BACKOFF_S = 30.0
  REFUSED_S = 60.0
  RETRY_S = 1.0
  WASHER_S = 7.0           # the driver's wipes spanning less than this: maybe the washer, nothing learned
  STILL_MPS = 0.3
  WIPES_PER_BLOCK = {5: 7, 6: 10}
  NEW_GAP_S = 20.0         # rain he knows of and the glass hasn't shown yet: a wipe this far apart

  def __init__(self, send, rate: float | None = None):
    self.send = send
    self.rate = rate           # new drops (W) a second standing still; None = no rain known
    self.rate_t = None
    self.last_wipe = None
    self.block_end = None
    self.block_level = None
    self.pause_from = None     # standing still after a Lo / Hi hold: waiting for the glass to show its rate
    self.stretch = None        # the last reading of the stretch under way (W, age)
    self.own = deque(maxlen=4)  # (from, until): wipes starting in one of these are ours
    self.backoff_until = -math.inf
    self.backoff_why = ""
    self.driver = []           # the driver's wipe times, this hands-off
    self.fronts = 0
    self.rear_due = False
    self.retry = None          # (command, at)
    self.last_cmd = None
    self.level = 0
    self.interval = None
    self.still_since = None
    self.stalk = None          # where the wiper stalk is, if the car tells

  # --- the stalk's position (patch 128) --------------------------------------------------------------------------
  def stalk_at(self, pos: str | None, t: float, v_ego: float | None, settings: dict) -> None:
    was, self.stalk = self.stalk, pos
    if pos in STALK_RUNS:
      self.driver = []         # the van runs them: nothing to time
      self._back_off(t, self.RETRY_S, "stalk")
    elif pos == "off" and was in STALK_RUNS:
      self._back_off(t, self.BACKOFF_S, "stalk")            # he turned them off: not right back on
    elif pos == STALK_AUTO and was != STALK_AUTO:
      if self.backoff_why == "stalk":
        self.backoff_until = min(self.backoff_until, t)     # he put it on Auto: no waiting
      self.driver = []
      if self.rate is None:
        self._learn(self.target(settings, False) / (self.NEW_GAP_S * self.speed_factor(v_ego, settings)), t, up_only=True)

  def van_wipe(self, t: float) -> None:
    """A wipe the van makes with the stalk on: the glass is clear, count from here."""
    self.last_wipe = t if self.last_wipe is None else max(self.last_wipe, t)

  # --- what the camera saw ---------------------------------------------------------------------------------------
  def seen_wipe(self, t: float) -> bool:
    """A wipe the camera saw (both passes). Not one of ours: the driver has the wipers. True when it wasn't ours."""
    if self.ours(t):
      return False
    if t >= self.backoff_until or self.backoff_why != "stalk":
      self.driver = []
    self.driver.append(t)
    self._back_off(t, self.BACKOFF_S, "stalk")
    return True

  def answer(self, result: str, t: float) -> None:
    """card's answer to one of our requests."""
    if result.endswith("not sent (busy)") and self.last_cmd is not None:
      self.retry = (self.last_cmd, t + self.RETRY_S)     # a door was running: ask again
    elif "refused by the car" in result or result.endswith("(no car data)"):
      self._back_off(t, self.REFUSED_S, "refused")

  def _back_off(self, t: float, s: float, why: str) -> None:
    self.backoff_until = max(self.backoff_until, t + s)
    self.backoff_why = why
    self.block_end = self.pause_from = self.retry = None
    self.rear_due = False

  # --- rate ------------------------------------------------------------------------------------------------------
  def _fade(self, t: float) -> None:
    if self.rate is not None and self.rate_t is not None and t > self.rate_t:
      self.rate *= 0.5 ** ((t - self.rate_t) / self.FADE_S)
    self.rate_t = t

  def _learn(self, observed: float, t: float, up_only: bool, at_once: bool = False, rise_max: float | None = None) -> None:
    self._fade(t)
    if self.rate is None or at_once:
      self.rate = max(observed, self.rate or 0.0) if up_only else observed
    elif observed > self.rate or not up_only:
      new = 0.5 * (self.rate + observed)
      self.rate = min(new, rise_max * self.rate) if rise_max is not None and self.rate > 0 else new

  def _timed(self, w: float, age: float, t: float) -> None:
    self._learn(max(0.0, w - self.NOISE) / max(age, 1.0), t, up_only=False, rise_max=self.RISE_MAX)

  def _end_stretch(self, t: float) -> None:
    """The stretch ended without reaching the wipe point (driving off, a wipe that wasn't for it): what it got to
    still times the glass, once it is long enough or clearly over the noise."""
    if self.stretch is not None and self.rate is not None:
      w, age = self.stretch
      if age >= self.LONG_S or (age >= self.SHORT_S and w >= self.CLEAR_W):
        self._timed(w, age, t)
    self.stretch = None

  def _after_driver(self, t: float, v_ego: float | None, settings: dict) -> None:
    """Hands-off over: at least the driver's pace."""
    times, self.driver = self.driver, []
    if not times or times[-1] - times[0] < self.WASHER_S and len(times) > 1:
      return
    if len(times) > 1:
      gap = float(np.median(np.diff(times)))
    else:
      gap = min(20.0, max(3.0, times[0] - self.last_wipe)) if self.last_wipe is not None and self.rate else self.NEW_GAP_S
    self._learn(self.target(settings, False) / (gap * self.speed_factor(v_ego, settings)), t, up_only=True)

  # --- settings --------------------------------------------------------------------------------------------------
  def target(self, settings: dict, standing: bool) -> float:
    w = self.TARGETS[int(settings.get("sens", 5)) - 1]
    return w * (self.STOP_MORE if standing and settings.get("stopSlow", True) else 1.0)

  def speed_factor(self, v_ego: float | None, settings: dict) -> float:
    if not settings.get("hwyFast", True) or v_ego is None:
      return 1.0
    return 1.0 + max(0.0, v_ego) / self.RAIN_MPS

  def pick(self, interval: float | None, settings: dict) -> int:
    if interval is None or interval > self.MAX_S:
      return 0
    if interval < self.HI_S and settings.get("max", "hi") != "lo":
      return self.HI
    if interval < self.LO_S:
      return self.LO
    return 1 if interval >= 15 else 2 if interval >= 10 else 3 if interval >= 6 else 4

  def plan(self, t: float, v_ego: float | None, settings: dict) -> tuple[int, float | None]:
    """(level, seconds between wipes) at the rate known now."""
    standing = v_ego is not None and abs(v_ego) < self.STILL_MPS
    self._fade(t)
    if not self.rate or self.rate <= 0:
      return 0, None
    interval = self.target(settings, standing) / (self.rate * self.speed_factor(v_ego, settings))
    return self.pick(interval, settings), interval

  def state(self, t: float, v_ego: float | None, settings: dict) -> tuple[str, int, float | None]:
    """(what it's doing, level, single-wipe interval) for the widget."""
    if t < self.backoff_until:
      return self.backoff_why, 0, None
    if self.block_end is not None:
      return self.NAMES[self.block_level], self.block_level, None
    lv, iv = self.plan(t, v_ego, settings)
    return self.NAMES[lv], lv, (round(iv, 1) if 0 < lv < self.LO else None)

  # --- each frame ------------------------------------------------------------------------------------------------
  def step(self, t: float, reading, v_ego: float | None, settings: dict) -> str | None:
    """Once a frame with DropMeter's reading; the request it sent, if any."""
    if t < self.backoff_until:
      self.stretch = None
      return None
    if self.driver and self.backoff_why == "stalk":
      self._after_driver(t, v_ego, settings)
    if self.retry is not None and t >= self.retry[1]:
      cmd, self.retry = self.retry[0], None
      return self._send(cmd)
    standing = v_ego is not None and abs(v_ego) < self.STILL_MPS
    if not standing:
      self.still_since = None
    elif self.still_since is None:
      self.still_since = t
    if reading is not None and self.last_wipe is not None and t - reading[1] <= self.last_wipe:
      reading = None         # its reference is from before our last wipe
    if reading is None:
      if not standing:
        self._end_stretch(t)
    else:
      if self.stretch is not None and reading[1] < self.stretch[1] - 1.0:
        self._end_stretch(t)     # a new reference: the last one's stretch is over
      self.stretch = (reading[0], reading[1])
    if self.block_end is not None:
      if t < self.block_end:
        return None
      self.block_end = None
      self.pause_from = t if standing else None
    if self.rear_due and (self.last_wipe is None or t - self.last_wipe > 2.0):
      self.rear_due = False
      return self._send("wipe rear")
    level, interval = self.plan(t, v_ego, settings)
    self.level, self.interval = level, interval
    if reading is not None and self.rate is None and reading[1] > self.START_AGE_S:
      reading = None           # too slow to be rain worth starting for
    if reading is not None and reading[0] >= self.target(settings, standing):
      self._timed(reading[0], reading[1], t)
      level, interval = self.plan(t, v_ego, settings)
      self.level, self.interval = level, interval
      self.stretch = None
      self.pause_from = None
      return self._wipe(t, max(level, 1), settings)
    if self.pause_from is not None:
      if standing and t - self.pause_from < self.PAUSE_S:
        return None
      self.pause_from = None
      self._end_stretch(t)
      level, interval = self.plan(t, v_ego, settings)
    if level == 0:
      return None
    if level >= self.LO:
      self._end_stretch(t)
      return self._wipe(t, level, settings)
    if self.last_wipe is None or t - self.last_wipe >= interval:
      since = max(-math.inf if self.last_wipe is None else self.last_wipe,
                  -math.inf if self.still_since is None else self.still_since)
      if standing and (reading is not None or t - since < self.METER_S):
        return None          # standing still the glass itself says when: the meter gets the time to read it
      self._end_stretch(t)
      return self._wipe(t, level, settings)
    return None

  def ours(self, t: float) -> bool:
    return any(a - 0.1 <= t <= b for a, b in self.own)

  def _wipe(self, t: float, level: int, settings: dict) -> str | None:
    if level >= self.LO:
      cmd = "wipe fast 10" if level == self.HI else "wipe front 10"
      self.block_end, self.block_level = t + self.START_S + self.BLOCK_S, level
      self.own.append((t, self.block_end + self.OWN_S))
      self.fronts += self.WIPES_PER_BLOCK[level]
    else:
      cmd = "wipe front"
      self.own.append((t, t + self.START_S + self.OWN_S))
      self.fronts += 1
    self.last_wipe = t
    rear = int(settings.get("rear", 0) or 0)
    if rear and self.fronts >= rear:
      self.fronts = 0
      self.rear_due = True
    return self._send(cmd)

  def _send(self, cmd: str) -> str:
    self.last_cmd = cmd
    self.send(cmd)
    return cmd


def write_request(cmd: str, path: str | None = None) -> None:
  path = path or WIPER_REQUEST
  try:
    with open(path + ".tmp", "w") as f:
      f.write(cmd)
    os.replace(path + ".tmp", path)
  except OSError:
    pass


class Log:
  """One JSON line a second (and one per wipe) in /data/starview/wipers/YYYY-MM-DD.jsonl; the oldest days go when
  the folder passes LOG_CAP_BYTES."""

  def __init__(self, folder: str | None = None, cap: int = LOG_CAP_BYTES):
    self.folder = folder or LOG_DIR
    self.cap = cap
    self.n = 0

  def write(self, rec: dict) -> None:
    try:
      os.makedirs(self.folder, exist_ok=True)
      path = os.path.join(self.folder, time.strftime("%Y-%m-%d", time.localtime(rec.get("t", time.time()))) + ".jsonl")  # noqa: TID251
      with open(path, "a") as f:
        f.write(json.dumps(rec, separators=(",", ":")) + "\n")
    except OSError:
      return
    self.n += 1
    if self.n % 600 == 1:
      self.trim()

  def trim(self) -> None:
    try:
      files = sorted(f for f in os.listdir(self.folder) if f.endswith(".jsonl"))
      sizes = {f: os.path.getsize(os.path.join(self.folder, f)) for f in files}
    except OSError:
      return
    total = sum(sizes.values())
    for f in files[:-1]:       # never today's
      if total <= self.cap:
        break
      try:
        os.unlink(os.path.join(self.folder, f))
        total -= sizes[f]
      except OSError:
        pass


def _r(x, nd=3):
  return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(x, nd)


class Watcher:
  """Blade, drops, and what to do about it, for one drive; frame() per camera frame with the brightness plane (any
  size: 1/8 of it for the blade, 1/4 for the drops on the comma; the low-res recording works as it is). `settings` is a
  callable giving the widget's settings (re-read by the process once a second); `send` hands a wipe request to card;
  `status` gets the widget's status once a second and on every change. Watch mode runs the same controller without
  sending anything: what it would do. The rain rate is kept across drives in `state_path` for STATE_S."""

  STATE_S = 20 * 60
  SAVE_S = 30.0

  def __init__(self, log: Log | None = None, settings=None, send=None, status=None, state_path: str | None = None,
               wall: float | None = None):
    self.blade = BladeWatch()
    self.drops = DropMeter()
    self.send = send or (lambda cmd: None)
    self.settings = settings or (lambda: dict(DEFAULTS))
    self.status = status
    self.log = log
    self.state_path = state_path
    rate = self._load_rate(wall)
    self.control = Controller(self._send, rate)
    self.auto = False
    self.n = 0
    self.second = None
    self.wipes_this_second = 0
    self.candidate = None       # a wipe not ours, waiting for its second pass
    self.events = []
    self.shown = None
    self.saved = (rate, None)

  def _send(self, cmd: str) -> None:
    if self.auto:
      self.send(cmd)

  def _load_rate(self, wall: float | None) -> float | None:
    if self.state_path is None:
      return None
    try:
      with open(self.state_path) as f:
        s = json.load(f)
      age = (wall if wall is not None else time.time()) - float(s["t"])  # noqa: TID251  wall clock across drives
      rate = float(s["rate"])
    except (OSError, ValueError, KeyError, TypeError):
      return None
    if not 0 <= age <= self.STATE_S or not math.isfinite(rate) or rate <= 0:
      return None
    return rate * 0.5 ** (age / Controller.FADE_S)

  def _save_rate(self, t: float, wall: float) -> None:
    rate, last = self.saved
    if self.state_path is None or (last is not None and t - last < self.SAVE_S) or self.control.rate == rate:
      return
    self.saved = (self.control.rate, t)
    try:
      os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
      with open(self.state_path + ".tmp", "w") as f:
        json.dump({"t": round(wall, 1), "rate": self.control.rate}, f)
      os.replace(self.state_path + ".tmp", self.state_path)
    except OSError:
      pass

  def frame(self, t: float, y_blade, y_glass=None, v_ego: float | None = None, wall: float | None = None) -> None:
    self.n += 1
    wall = wall if wall is not None else t
    cfg = self.settings()
    self.auto = cfg.get("mode") == "auto"
    self.control.stalk_at(cfg.get("stalk"), t, v_ego, cfg)
    event = self.blade.feed(t, region_means(y_blade))
    self.drops.blade(event)
    if event == "wipe":
      self.wipes_this_second += 1
      ago = t - self.blade.wipe_t          # reported once its upward pass is over
      if not self.control.ours(self.blade.wipe_t):
        self.candidate = self.blade.wipe_t
      self._event({"ev": "wipe", "t": _r(wall - ago, 2), "v": _r(v_ego, 2)})
    if self.candidate is not None:
      if self.blade.paired(self.candidate):
        if cfg.get("stalk") in (STALK_AUTO, *STALK_RUNS):
          self.control.van_wipe(self.candidate)
        elif self.control.seen_wipe(self.candidate):
          self._event({"ev": "stalk", "t": _r(wall - (t - self.candidate), 2), "v": _r(v_ego, 2)})
        self.candidate = None
      elif t - self.candidate > BladeWatch.PAIR_S[1] + 0.5:
        self.candidate = None
    self.drops.speed(t, v_ego)
    if y_glass is not None and self.n % GLASS_EVERY == 0:
      self.drops.sample(t, y_glass, self.blade.open)
    reading = self.drops.reading
    cmd = self.control.step(t, reading, v_ego, cfg)
    if cmd is not None:
      self._event({"ev": "cmd" if self.auto else "would", "t": _r(wall, 2), "cmd": cmd, "v": _r(v_ego, 2),
                   "w": _r(reading[0]) if reading else None, "rate": _r(self.control.rate, 4)})
    st = self.widget_status(t, reading, v_ego, cfg, wall)
    sec = int(t)
    if self.second is None:
      self.second = sec
    changed = self.shown is None or (st["m"], st["st"], st["lv"]) != (self.shown["m"], self.shown["st"], self.shown["lv"])
    if sec != self.second:
      self.second = sec
      self._event({"t": _r(wall), "v": _r(v_ego, 2), "w": _r(reading[0]) if reading else None,
                   "age": _r(reading[1], 1) if reading else None, "ref": reading[2] if reading else None,
                   "steady": _r(self.drops.steady, 2), "corr": _r(self.drops.corr, 3), "mv": self.drops.moves,
                   "rate": _r(self.control.rate, 4), "iv": _r(self.control.interval, 1),
                   "wp": self.wipes_this_second, "wpm": _r(self.blade.per_minute(t), 1), "m": st["m"], "st": st["st"],
                   "lv": st["lv"], "sp": cfg.get("stalk")})
      self.wipes_this_second = 0
      changed = True
      self._save_rate(t, wall)
    if changed:
      self.shown = st
      if self.status is not None:
        self.status(st)

  def widget_status(self, t: float, reading, v_ego: float | None, cfg: dict, wall: float) -> dict:
    """What the widget shows. st: "idle" / "single" (iv: seconds apart) / "lo" / "hi" / "stalk" (the driver's wipers) /
    "refused" (the car said no); in watch mode st "watch" with what it would do in `would`. wet: the new water since
    the last wipe against the sensitivity's target, drawn so the target sits at thr (null while driving: no reading)."""
    standing = v_ego is not None and abs(v_ego) < Controller.STILL_MPS
    target = self.control.target(cfg, standing)
    out = {"t": round(wall, 2), "m": cfg.get("mode", "watch"), "thr": WET_MARK,
           "wet": _r(min(1.0, WET_MARK * reading[0] / target), 2) if reading else None,
           "wpm": _r(self.blade.per_minute(t), 1), "lv": 0, "iv": None}
    st, lv, iv = self.control.state(t, v_ego, cfg)
    if out["m"] == "auto":
      out["st"], out["lv"], out["iv"] = st, lv, iv
    else:
      out["st"] = "watch"
      out["would"] = ("off" if lv == 0 else "lo" if lv == Controller.LO else "hi" if lv == Controller.HI else
                      f"single {iv:.0f}s")
    return out

  def _event(self, rec: dict) -> None:
    self.events.append(rec)
    if len(self.events) > 4000:
      del self.events[:2000]
    if self.log is not None:
      self.log.write(rec)


class _Settings:
  """The widget's settings for the process with the stalk's position laid over them, re-read at most twice a second (three
  stat()s)."""

  def __init__(self, path: str | None = None, stalk_path: str | None = None):
    self.path = path or SETTINGS_PATH
    self.stalk_path = stalk_path or STALK_PATH
    self.value = effective(load_settings(self.path), read_stalk(self.stalk_path), _picked_at())
    self.mtime = None
    self.checked = 0.0

  @staticmethod
  def _mtime(path: str):
    try:
      return os.stat(path).st_mtime_ns
    except OSError:
      return None

  def __call__(self) -> dict:
    now = time.monotonic()
    if now - self.checked >= 0.5:
      self.checked = now
      m = self._mtime(self.path), self._mtime(self.stalk_path), self._mtime(PICK_PATH)
      if m != self.mtime:
        self.mtime = m
        self.value = effective(load_settings(self.path), read_stalk(self.stalk_path), _picked_at())
    return self.value


def _write_status(st: dict, path: str | None = None) -> None:
  path = path or STATUS_PATH
  try:
    with open(path + ".tmp", "w") as f:
      json.dump(st, f, separators=(",", ":"))
    os.replace(path + ".tmp", path)
  except OSError:
    pass


class _Answers:
  """card's answers to our wipe requests (WIPER_RESULT), handed to the controller once each."""

  def __init__(self, path: str | None = None):
    self.path = path or WIPER_RESULT
    self.seen = time.time()  # noqa: TID251  card writes wall-clock times
    self.checked = 0.0

  def poll(self, control: Controller, t: float) -> None:
    now = time.monotonic()
    if now - self.checked < 0.25:
      return
    self.checked = now
    try:
      with open(self.path) as f:
        r = json.load(f)
    except (OSError, ValueError):
      return
    when = float(r.get("time", 0))
    if when > self.seen:
      self.seen = when
      control.answer(str(r.get("result", "")), t)


def _configure_process() -> None:
  try:
    from openpilot.common.realtime import drop_realtime, set_core_affinity
    from openpilot.starpilot.vision_cpu import LITTLE_CORES
    drop_realtime()
    set_core_affinity(list(LITTLE_CORES))
  except Exception:
    pass


def run() -> None:
  """The process starviewd starts while openpilot is started. Stops by itself when the mode turns off or starviewd
  goes; leaves no status behind."""
  import openpilot.cereal.messaging as messaging
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal.visionipc import VisionStreamType
  _configure_process()
  try:
    _run(messaging, VisionIpcClient, VisionStreamType)
  finally:
    try:
      os.unlink(STATUS_PATH)
    except OSError:
      pass


def _run(messaging, VisionIpcClient, VisionStreamType) -> None:
  sm = messaging.SubMaster(["carState"])
  settings = _Settings()
  answers = _Answers()
  watcher = Watcher(Log(), settings=settings, send=write_request, status=_write_status, state_path=STATE_PATH)
  parent = os.getppid()
  client = None
  v_ego = None
  last_mode = 0.0
  while True:
    now = time.monotonic()
    if now - last_mode > 5:
      last_mode = now
      if mode() == "off" or os.getppid() != parent:    # switched off, or starviewd is gone
        return
    if client is None or not client.is_connected():
      streams = VisionIpcClient.available_streams("camerad", block=False)
      wanted = (VisionStreamType.VISION_STREAM_NARROW_ROAD if VisionStreamType.VISION_STREAM_NARROW_ROAD in streams else
                VisionStreamType.VISION_STREAM_WIDE_ROAD if VisionStreamType.VISION_STREAM_WIDE_ROAD in streams else None)
      if wanted is None:
        time.sleep(1)
        continue
      client = VisionIpcClient("camerad", wanted, True)
      if not client.connect(False):
        client = None
        time.sleep(0.5)
        continue
    buf = client.recv(100)
    if buf is None:
      continue
    stride, width, height = int(client.stride), int(client.width), int(client.height)
    if stride < width or width <= 0 or height <= 0:
      continue
    data = np.frombuffer(buf.data, dtype=np.uint8)
    if data.size < stride * height:
      continue
    y = data[:stride * height].reshape(height, stride)
    y_blade = y[::8, :width:8].copy()
    y_glass = y[::4, :width:4].copy() if (watcher.n + 1) % GLASS_EVERY == 0 else None
    if watcher.n % 20 == 0:
      sm.update(0)
      if sm.seen["carState"]:
        v_ego = float(sm["carState"].vEgo)
    now = time.monotonic()
    answers.poll(watcher.control, now)
    watcher.frame(now, y_blade, y_glass, v_ego, time.time())  # noqa: TID251  log time is wall clock


def main() -> None:
  try:
    os.nice(max(0, 10 - os.getpriority(os.PRIO_PROCESS, 0)))
  except (AttributeError, OSError):
    pass
  run()


class Supervisor:
  """starviewd's side: the watcher runs as its own process only while openpilot is started (no replay) and the mode
  isn't off; one that exits by itself is tried again after RETRY_S."""
  RETRY_S = 30.0
  MODULE = "openpilot.starpilot.system.starview.auto_wipers"
  NAME = "auto wipers watcher"

  @staticmethod
  def folder() -> str:
    return LOG_DIR

  def __init__(self, popen=None, log=None):
    import subprocess
    self._popen = popen or subprocess.Popen
    self._log = log or (lambda msg: None)
    self.proc = None
    self.next_try = 0.0

  def tick(self, want: bool, now: float) -> None:
    import subprocess
    if self.proc is not None and self.proc.poll() is not None:
      self._log(f"starview: {self.NAME} exited ({self.proc.returncode})")
      self.proc = None
      self.next_try = now + self.RETRY_S
    if want and self.proc is None and now >= self.next_try:
      try:
        os.makedirs(self.folder(), exist_ok=True)
        err = open(os.path.join(self.folder(), "process.log"), "w")
      except OSError:
        err = subprocess.DEVNULL
      try:
        self.proc = self._popen(["nice", "-n", "10", sys.executable, "-m", self.MODULE], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=err)
      except OSError as e:
        self._log(f"starview: {self.NAME}: {e}")
        self.next_try = now + self.RETRY_S
      finally:
        if err is not subprocess.DEVNULL:
          err.close()
    elif not want and self.proc is not None:
      self.stop()

  def stop(self) -> None:
    import subprocess
    proc, self.proc = self.proc, None
    if proc is None:
      return
    try:
      proc.terminate()
      proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
      proc.kill()
    except OSError:
      pass


if __name__ == "__main__":
  main()
