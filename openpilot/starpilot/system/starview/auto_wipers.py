"""Automatic wipers (fork patches 98 and 99, CLAUDE.md "Fork history" 58).

The comma's road camera sits inside the wipers' sweep (owner's van, Dec 14). Two things it can see:
- the blade crossing: one part of the picture dims 2 - 10 % for a frame or two as the blade passes, parked or driving,
  day or night - so it knows when the wipers run and how fast (the Sienna: Lo one wipe every 1.47 s, Hi every 1.0 s;
  a single wipe is one Lo cycle). BladeWatch.
- the glass getting wet between wipes: the lit parts of the picture lose sharpness as drops build up (parked in light
  rain at night: about 40 % after 45 - 60 s) and a wipe brings it back at once. A car's lights on wet glass blur it
  too for a few seconds (glare), so those samples don't count. GlassMeter.

While openpilot is started, starviewd runs this file as its own process (nice 10, on the little cores like the
speed-sign reader). Modes (the tablet's wipers widget, /data/starview/auto_wipers.json):
- "watch": logs once a second what it sees and what it would do (Shadow) to /data/starview/wipers/ - never wipes.
- "auto" (patch 99): wipes, through patch 97's wipe requests in a file of their own (card's car_doors.py). Controller:
  single wipes 20 / 12 / 7 / 4 s apart, then Lo, then Hi - up when the glass gets wet before the next wipe, down one
  step after a stretch that stayed clear; Lo and Hi run in 10 s holds, each followed by a short pause to see how fast
  the glass fills. A wipe the comma didn't ask for (the stalk, the washer) and it backs off for 30 s.
- "off": not running. The old /data/starview/auto_wipers file saying "off" still stops it.
The widget reads /dev/shm/starview_wipers.json (status, once a second and on every change) through starviewd.

Cost: per frame (20 Hz) the mean of 5 parts of a 1/8-size copy of the picture's brightness; every 3rd frame the
sharpness of a 1/4-size copy. No GPS, no pictures saved.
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
MODES = ("off", "watch", "auto")
LOG_DIR = "/data/starview/wipers"
LOG_CAP_BYTES = 30 * 1024 * 1024
GLASS_EVERY = 3          # frames between sharpness samples (20 Hz camera: ~7x a second)
# sensitivity 1 (waits for more water) - 10 (wipes sooner): how much sharpness the glass may lose before a wipe
THRESHOLDS = (0.45, 0.40, 0.35, 0.30, 0.25, 0.21, 0.18, 0.15, 0.12, 0.10)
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


def mode(path: str | None = None, settings_path: str | None = None) -> str:
  try:
    with open(path or MODE_PATH) as f:
      if f.read().strip() == "off":
        return "off"
  except OSError:
    pass
  return load_settings(settings_path)["mode"]


def threshold(settings: dict) -> float:
  return THRESHOLDS[int(settings.get("sens", 5)) - 1]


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
  of its upward pass."""
  DIP = 0.02
  BURST_GAP_S = 0.25
  SAME_WIPE_S = 0.7
  CLEAR_S = 0.5
  DARK = 3.0             # a part this dark (0-255) can't show a crossing
  TOP, BOTTOM = 0, 1

  def __init__(self):
    self.win = deque(maxlen=5)
    self.burst = []            # (t, h) of the pass under way
    self.wipe_t = None
    self.last_cross = None
    self.open = False
    self.wipes = deque()       # wipe start times, last 60 s
    self.cleared_at = None

  def _going_up(self) -> bool:
    """The pass starts at the bottom (the blade coming up) rather than at the top (coming back down). Only the first
    frame counts: on Hi the way up and the way back can run into one pass."""
    first = self.burst[0][1]
    return bool(first[self.BOTTOM] < first[self.TOP])

  def _close_burst(self) -> str | None:
    if not self.burst:
      return None
    t0, up = self.burst[0][0], self._going_up()
    self.burst = []
    if up and (self.wipe_t is None or t0 - self.wipe_t >= self.SAME_WIPE_S):
      self.wipe_t = t0
      self.wipes.append(t0)
      return "wipe"
    return None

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
      if self.last_cross is not None and tm - self.last_cross > self.BURST_GAP_S:
        event = self._close_burst()
      self.burst.append((tm, h))
      self.last_cross = tm
      self.open = True
    elif self.open:
      if self.burst and tm - self.last_cross > self.BURST_GAP_S:
        event = self._close_burst()
      elif tm - self.last_cross >= self.CLEAR_S:
        self.open = False
        self.cleared_at = tm
        event = "clear"
    while self.wipes and self.wipes[0] < tm - 60:
      self.wipes.popleft()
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


def laplacian(f: np.ndarray) -> np.ndarray:
  return np.abs(4 * f[1:-1, 1:-1] - f[:-2, 1:-1] - f[2:, 1:-1] - f[1:-1, :-2] - f[1:-1, 2:])


class GlassMeter:
  """How wet the glass is: the sharpness of the lit parts of the picture (tiles brighter than LIT) against the same
  right after the last wipe (CLEAN_S of samples from BladeWatch's "clear": short, so heavy rain hasn't covered the
  glass again yet). Samples where the bright pixels are more
  than GLARE x their just-wiped share (a car's lights on the glass) don't count."""
  TILE = (22, 26)          # pixels at about 480 x 300
  LIT = 30.0
  BRIGHT = 200.0
  GLARE = 1.5
  CLEAN_S = 0.75
  RECENT_S = 1.0

  def __init__(self):
    self.samples = deque()     # (t, lit_sharp, bright)
    self.clean = None          # (lit_sharp, bright) right after the last wipe
    self.clean_t = None
    self._collect_from = None
    self._collected = []

  def features(self, y) -> tuple[float, float]:
    f = np.asarray(y, dtype=np.float32)
    lap = laplacian(f)
    th, tw = self.TILE
    ny, nx = lap.shape[0] // th, lap.shape[1] // tw
    if ny == 0 or nx == 0:
      return math.nan, 0.0
    sharp = lap[:ny * th, :nx * tw].reshape(ny, th, nx, tw).mean(axis=(1, 3))
    lit = f[1:1 + ny * th, 1:1 + nx * tw].reshape(ny, th, nx, tw).mean(axis=(1, 3)) > self.LIT
    lit_sharp = float(sharp[lit].mean()) if lit.any() else math.nan
    return lit_sharp, float((f > self.BRIGHT).mean())

  def wiped(self, t: float) -> None:
    """The blade is down and the glass just wiped: the next CLEAN_S of samples are the clean glass."""
    self._collect_from = t
    self._collected = []

  def sample(self, t: float, y) -> tuple[float, float]:
    lit_sharp, bright = self.features(y)
    self.samples.append((t, lit_sharp, bright))
    while self.samples and self.samples[0][0] < t - 10:
      self.samples.popleft()
    if self._collect_from is not None:
      if t - self._collect_from <= self.CLEAN_S:
        if math.isfinite(lit_sharp):
          self._collected.append((lit_sharp, bright))
      else:
        if self._collected:
          arr = np.array(self._collected)
          self.clean = (float(np.median(arr[:, 0])), float(np.median(arr[:, 1])))
          self.clean_t = self._collect_from
        self._collect_from = None
    return lit_sharp, bright

  def glare(self, bright: float) -> bool:
    return self.clean is not None and bright > self.GLARE * self.clean[1] + 0.001

  def wet(self, now: float) -> float | None:
    """0 = as sharp as right after the last wipe, 1 = nothing sharp left; None before the first wipe, while
    collecting, or with only glare in the last RECENT_S."""
    if self.clean is None or self.clean[0] <= 0 or self._collect_from is not None:
      return None
    recent = [s for t, s, b in self.samples if t >= now - self.RECENT_S and math.isfinite(s) and not self.glare(b)]
    if not recent:
      return None
    return float(min(1.0, max(0.0, 1.0 - float(np.median(recent)) / self.clean[0])))


class Shadow:
  """What auto wipers would do - logged only. Wipe when the glass has been WET wetter than right after the last wipe for
  HOLD_S; the time that took after a wipe (fill) picks the speed: under LO_FILL_S Lo, under HI_FILL_S Hi, else single
  wipes about `fill` apart (at most MAX_WAIT_S). Standing still: one step slower (Hi -> Lo -> single wipes)."""
  WET = 0.25
  HOLD_S = 1.0
  LO_FILL_S = 2.0
  HI_FILL_S = 1.0
  MAX_WAIT_S = 20.0
  STILL_MPS = 0.3

  def __init__(self):
    self.cleared = None
    self.over_since = None
    self.fill = None
    self.fired = False

  def clear(self, t: float) -> None:
    self.cleared = t
    self.over_since = None
    self.fired = False

  def step(self, t: float, wet: float | None) -> bool:
    """True once per wipe-to-wipe stretch: now is when it would wipe."""
    if wet is None or wet < self.WET:
      self.over_since = None
      return False
    if self.over_since is None:
      self.over_since = t
    if self.fired or t - self.over_since < self.HOLD_S:
      return False
    self.fired = True
    if self.cleared is not None:
      self.fill = t - self.cleared
    return True

  def level(self, v_ego: float | None) -> str:
    if self.fill is None:
      return "off"
    steps = ["single", "lo", "hi"]
    i = 2 if self.fill < self.HI_FILL_S else 1 if self.fill < self.LO_FILL_S else 0
    if v_ego is not None and abs(v_ego) < self.STILL_MPS and i > 0:
      i -= 1
    if steps[i] == "single":
      return f"single {min(self.MAX_WAIT_S, max(self.LO_FILL_S, self.fill)):.0f}s"
    return steps[i]


class Controller:
  """Auto mode: what to wipe and when. Levels: idle, single wipes every 20 / 12 / 7 / 4 s, Lo, Hi.
  - idle: the first time the glass gets wet (FIRE_S over the sensitivity's threshold) -> one wipe, then every 12 s.
  - single wipes: wet before the next one is due -> wipe now, and faster (how soon the glass got wet after the blade
    cleared it picks the level: under LO_FILL_S Lo); still clear when the next one is due (under half the threshold)
    -> no wipe, one step slower (from every 20 s back to idle); can't tell (glare, a dark street) -> wipe.
  - after each wipe its wetness doesn't count until the camera has seen the blade clear the glass (at most
    CLEAR_WAIT_S): until then the glass it measures is the one before the wipe.
  - Lo / Hi: held BLOCK_S at a time; after each block a pause of TEST_GAP to see how fast the glass fills (under
    HI_FILL_S Hi, under LO_FILL_S Lo, else every 4 s); nothing by the end of the pause -> one step slower.
  - the settings: standing still one step slower, above 50 mph one step faster, never Hi with max "lo"; a rear wipe
    every `rear` front wipes.
  - a wipe the camera sees that the comma didn't ask for (the stalk, the washer): back off for BACKOFF_S after the last
    one, starting again from idle. The car refusing a wipe: back off for REFUSED_S.
  It never decides from the blade alone: the glass must look wet to start anything."""
  NAMES = ("idle", "single", "single", "single", "single", "lo", "hi")
  INTERVAL = (None, 20.0, 12.0, 7.0, 4.0)
  LO, HI = 5, 6
  BLOCK_S = 10.0
  START_S = 0.5            # a request starts the wipers within ~0.5 s (card looks 4x a second, then the session)
  TEST_GAP = {5: 4.0, 6: 2.5}
  HI_FILL_S, LO_FILL_S = 1.2, 2.5
  FIRE_S = 0.5
  CLEAR_WAIT_S = 4.0
  OWN_S = 2.5              # wipes seen until this long after one of ours ends are ours
  BACKOFF_S = 30.0
  REFUSED_S = 60.0
  RETRY_S = 1.0
  STILL_MPS, HIGHWAY_MPS = 0.3, 22.35
  WIPES_PER_BLOCK = {5: 7, 6: 10}

  def __init__(self, send):
    self.send = send
    self.level = 0
    self.last_wipe = None
    self.due_from = None       # the next single wipe is due an interval after this
    self.block_end = None
    self.block_level = None
    self.testing = None        # (level, block ended at) after a Lo / Hi block
    self.over_since = None
    self.cleared = None
    self.own_until = -math.inf
    self.backoff_until = -math.inf
    self.backoff_why = ""
    self.fronts = 0
    self.rear_due = False
    self.retry = None          # (command, at)
    self.last_cmd = None

  def effective(self, level: int, v_ego: float | None, settings: dict) -> int:
    lv = level
    if lv > 0 and v_ego is not None:
      if settings.get("stopSlow", True) and abs(v_ego) < self.STILL_MPS:
        lv -= 1
      elif settings.get("hwyFast", True) and v_ego > self.HIGHWAY_MPS and lv < self.HI:
        lv += 1
    if settings.get("max", "hi") == "lo":
      lv = min(lv, self.LO)
    return lv

  def seen_wipe(self, t: float) -> bool:
    """A wipe the camera saw. Not one of ours: the driver has the wipers - back off. True when it wasn't ours."""
    if t <= self.own_until:
      return False
    self._back_off(t, self.BACKOFF_S, "stalk")
    return True

  def clear(self, t: float) -> None:
    self.cleared = t
    self.over_since = None

  def answer(self, result: str, t: float) -> None:
    """card's answer to one of our requests."""
    if result.endswith("not sent (busy)") and self.last_cmd is not None:
      self.retry = (self.last_cmd, t + self.RETRY_S)     # a door was running: ask again
    elif "refused by the car" in result or result.endswith("(no car data)"):
      self._back_off(t, self.REFUSED_S, "refused")

  def _back_off(self, t: float, s: float, why: str) -> None:
    self.backoff_until = max(self.backoff_until, t + s)
    self.backoff_why = why
    self.level = 0
    self.block_end = self.testing = self.retry = None
    self.rear_due = False

  def state(self, t: float, v_ego: float | None, settings: dict) -> tuple[str, int, float | None]:
    """(what it's doing, level, single-wipe interval) for the widget."""
    if t < self.backoff_until:
      return self.backoff_why, 0, None
    if self.block_end is not None:
      return self.NAMES[self.block_level], self.block_level, None
    lv = self.testing[0] if self.testing else self.effective(self.level, v_ego, settings)
    lv = min(lv, self.HI)
    return self.NAMES[lv], lv, (self.INTERVAL[lv] if 0 < lv < self.LO else None)

  def step(self, t: float, wet: float | None, v_ego: float | None, settings: dict) -> str | None:
    """Once a frame; the request it sent, if any."""
    if t < self.backoff_until:
      return None
    if self.retry is not None and t >= self.retry[1]:
      cmd, self.retry = self.retry[0], None
      return self._send(cmd)
    thr = threshold(settings)
    wiped = self.last_wipe is None or (self.cleared is not None and self.cleared >= self.last_wipe)
    if not wiped and t - self.last_wipe < self.CLEAR_WAIT_S:
      wet = None                                         # the blade hasn't cleared the glass yet
    if wet is None or wet < thr:
      self.over_since = None
    elif self.over_since is None:
      self.over_since = t
    fired = self.over_since is not None and t - self.over_since >= self.FIRE_S
    if self.block_end is not None:
      if t < self.block_end:
        return None
      self.testing, self.block_end = (self.block_level, t), None
      return None
    if self.testing is not None:
      lv, ended = self.testing
      start = self.cleared if self.cleared is not None and self.cleared >= ended else None
      if start is None and t - ended > 3.0:
        start = ended + 1.5
      if start is None:
        return None
      if fired:
        fill = max(0.0, self.over_since - start)
        self.testing = None
        self.level = self.HI if fill < self.HI_FILL_S else self.LO if fill < self.LO_FILL_S else 4
        return self._wipe(t, v_ego, settings)
      if t - start >= self.TEST_GAP[lv]:
        self.testing = None
        self.level = lv - 1
        return self._wipe(t, v_ego, settings)
      return None
    if self.rear_due and (self.last_wipe is None or t - self.last_wipe > 2.0):
      self.rear_due = False
      return self._send("wipe rear")
    if self.level == 0:
      if fired:
        self.level = 2
        return self._wipe(t, v_ego, settings)
      return None
    since = t - self.due_from if self.due_from is not None else math.inf
    if fired:
      ref = self.cleared if wiped and self.cleared is not None else self.last_wipe
      fill = self.over_since - ref if ref is not None else math.inf
      new = self.LO if fill < self.LO_FILL_S else 4 if fill < 5 else 3 if fill < 9 else 2 if fill < 15 else 1
      self.level = max(self.level, new)
      return self._wipe(t, v_ego, settings)
    eff = self.effective(self.level, v_ego, settings)
    due = self.INTERVAL[eff] if 0 < eff < self.LO else (0.0 if eff >= self.LO else None)
    if due is not None and since >= due:
      if wet is not None and wet < thr / 2:
        self.level -= 1                                  # still clear: no wipe, one step slower, due again later
        self.due_from = t
        return None
      return self._wipe(t, v_ego, settings)
    return None

  def _wipe(self, t: float, v_ego: float | None, settings: dict) -> str | None:
    lv = self.effective(self.level, v_ego, settings)
    if lv >= self.LO:
      cmd = "wipe fast 10" if lv == self.HI else "wipe front 10"
      self.block_end, self.block_level = t + self.START_S + self.BLOCK_S, lv
      self.own_until = self.block_end + self.OWN_S
      self.fronts += self.WIPES_PER_BLOCK[lv]
    else:
      cmd = "wipe front"
      self.own_until = t + self.START_S + self.OWN_S
      self.fronts += 1
    self.last_wipe = self.due_from = t
    self.over_since = None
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
  """Blade, glass, and what to do about it, for one drive; frame() per camera frame with the brightness plane (any size:
  1/8 of it for the blade, 1/4 for the glass on the comma; the low-res recording works as it is). `settings` is a
  callable giving the widget's settings (re-read by the process once a second); `send` hands a wipe request to card;
  `status` gets the widget's status once a second and on every change."""

  RUNNING_S = 3.0

  def __init__(self, log: Log | None = None, settings=None, send=None, status=None):
    self.blade = BladeWatch()
    self.glass = GlassMeter()
    self.shadow = Shadow()
    self.control = Controller(send or (lambda cmd: None))
    self.settings = settings or (lambda: dict(DEFAULTS))
    self.status = status
    self.log = log
    self.n = 0
    self.second = None
    self.wipes_this_second = 0
    self.would = False
    self.glare_samples = 0
    self.events = []
    self.shown = None

  def frame(self, t: float, y_blade, y_glass=None, v_ego: float | None = None, wall: float | None = None) -> None:
    self.n += 1
    wall = wall if wall is not None else t
    cfg = self.settings()
    auto = cfg.get("mode") == "auto"
    event = self.blade.feed(t, region_means(y_blade))
    if event == "wipe":
      self.wipes_this_second += 1
      ago = t - self.blade.wipe_t          # reported once its upward pass is over
      theirs = auto and self.control.seen_wipe(self.blade.wipe_t)
      self._event({"ev": "wipe", "t": _r(wall - ago, 2), "v": _r(v_ego, 2), "wet": _r(self.glass.wet(t), 2),
                   **({"stalk": 1} if theirs else {})})
    elif event == "clear":
      self.glass.wiped(t)
      self.shadow.clear(t)
      self.control.clear(t)
    if y_glass is not None and self.n % GLASS_EVERY == 0:
      _, bright = self.glass.sample(t, y_glass)
      self.glare_samples += self.glass.glare(bright)
    wet = self.glass.wet(t)
    if auto:
      cmd = self.control.step(t, wet, v_ego, cfg)
      if cmd is not None:
        self._event({"ev": "cmd", "t": _r(wall, 2), "cmd": cmd, "v": _r(v_ego, 2), "wet": _r(wet, 2)})
    else:
      running = self.blade.recent(t, self.RUNNING_S)       # the wipers are going anyway: nothing to decide
      if self.shadow.step(t, None if running else wet):
        self.would = True
        self._event({"ev": "would", "t": _r(wall), "fill": _r(self.shadow.fill, 1), "v": _r(v_ego, 2)})
    st = self.widget_status(t, wet, v_ego, cfg, wall)
    sec = int(t)
    if self.second is None:
      self.second = sec
    changed = self.shown is None or (st["m"], st["st"], st["lv"]) != (self.shown["m"], self.shown["st"], self.shown["lv"])
    if sec != self.second:
      self.second = sec
      s = self.glass.samples[-1] if self.glass.samples else (None, None, None)
      self._event({"t": _r(wall), "v": _r(v_ego, 2), "wet": _r(wet), "ls": _r(s[1], 2),
                   "br": _r(s[2], 4), "clean": _r(self.glass.clean[0], 2) if self.glass.clean else None,
                   "gl": self.glare_samples, "wp": self.wipes_this_second, "wpm": _r(self.blade.per_minute(t), 1),
                   "would": int(self.would), "lvl": self.shadow.level(v_ego), "m": st["m"], "st": st["st"],
                   "lv": st["lv"]})
      self.wipes_this_second = 0
      self.glare_samples = 0
      self.would = False
      changed = True
    if changed:
      self.shown = st
      if self.status is not None:
        self.status(st)

  def widget_status(self, t: float, wet: float | None, v_ego: float | None, cfg: dict, wall: float) -> dict:
    """What the widget shows. st: auto - "idle" / "single" (iv: seconds apart) / "lo" / "hi" / "stalk" (the driver's
    wipers) / "refused" (the car said no); watch - "watch" with what it would do in `would`."""
    out = {"t": round(wall, 2), "m": cfg.get("mode", "watch"), "wet": _r(wet, 2), "thr": threshold(cfg),
           "wpm": _r(self.blade.per_minute(t), 1), "lv": 0, "iv": None}
    if out["m"] == "auto":
      out["st"], out["lv"], out["iv"] = self.control.state(t, v_ego, cfg)
    else:
      out["st"] = "watch"
      out["would"] = self.shadow.level(v_ego)
    return out

  def _event(self, rec: dict) -> None:
    self.events.append(rec)
    if len(self.events) > 4000:
      del self.events[:2000]
    if self.log is not None:
      self.log.write(rec)


class _Settings:
  """The widget's settings for the process, re-read at most once a second (one stat())."""

  def __init__(self, path: str | None = None):
    self.path = path or SETTINGS_PATH
    self.value = load_settings(self.path)
    self.mtime = None
    self.checked = 0.0

  def __call__(self) -> dict:
    now = time.monotonic()
    if now - self.checked >= 1.0:
      self.checked = now
      try:
        m = os.stat(self.path).st_mtime
      except OSError:
        m = None
      if m != self.mtime:
        self.mtime = m
        self.value = load_settings(self.path)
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
  watcher = Watcher(Log(), settings=settings, send=write_request, status=_write_status)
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

  def __init__(self, popen=None, log=None):
    import subprocess
    self._popen = popen or subprocess.Popen
    self._log = log or (lambda msg: None)
    self.proc = None
    self.next_try = 0.0

  def tick(self, want: bool, now: float) -> None:
    import subprocess
    if self.proc is not None and self.proc.poll() is not None:
      self._log(f"starview: auto wipers watcher exited ({self.proc.returncode})")
      self.proc = None
      self.next_try = now + self.RETRY_S
    if want and self.proc is None and now >= self.next_try:
      try:
        os.makedirs(LOG_DIR, exist_ok=True)
        err = open(os.path.join(LOG_DIR, "process.log"), "w")
      except OSError:
        err = subprocess.DEVNULL
      try:
        self.proc = self._popen(["nice", "-n", "10", sys.executable, "-m", self.MODULE], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=err)
      except OSError as e:
        self._log(f"starview: auto wipers watcher: {e}")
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
