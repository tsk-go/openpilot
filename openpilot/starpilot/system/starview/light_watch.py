#!/usr/bin/env python3
"""Traffic lights seen by the road camera - watching only (fork patch 149).

Upstream has no rule for an orange light, and the driving model can follow a car through one, even through the first
second of red. Before anything may brake for a light, its color has to be read reliably. This reads it and writes it
down: which lights, their color, how far, and the color the van went past them with. It sends nothing to anything that
drives; no message, no param, no file another process reads.

While openpilot is started, starviewd runs this file as its own process (on the little cores, like auto_wipers.py). A few
times a second, on the full road picture:

  1. The picture's color plane above the horizon is searched for small spots of a lamp's red, orange or green
     (`blobs`): a lit lamp stands far from sky, trees and poles there. Costs almost nothing.
  2. A spot is followed from look to look (`Tracks`) by the van's own speed, turning and tilt (deviceMotion: the nose
     goes up and down with gas and brake by more than a far light's height in the picture). Its climb over the way driven
     gives how high it hangs and how far it is (`Track.fit`): things that move with traffic, or hang where no light
     hangs, drop out.
  3. A small network (YOLOX-Nano, Apache 2.0, cut to a 128-pixel input) looks at the spot's surroundings a few times:
     a traffic light or not. At night it often can't see the housing: a spot that hung still at a light's height over
     PLACE_M driven counts too. Each line says which ("by").
  4. Every light confirmed that way: its colors with their times, and at the end the color as the van went past.

Patch 154 (Jan 1): on the comma a look cost 110 ms (10 on a PC), four fifths of it the network, so it got one look a second
instead of five: too few for an orange light of 3 s. Now the network runs in a thread of its own (`Beside`), at its own
share of a core and only for spots near our way, while the looks go on; and the spots are found in half the time.

It keeps itself under CPU_SHARE of one core (the network NET_SHARE more) by looking less often, runs behind everything else there and is the first to
go when memory runs out. Everything goes to /data/starview/lights/YYYY-MM-DD.jsonl, with small cut-outs of the lights
beside it to check the reading by eye; the changes also go to the drive's own log (`starview.light`).
Off: /data/starview/no_light_watch."""
import json
import math
import os
import queue
import sys
import threading
import time

import numpy as np

OFF_FLAG = "/data/starview/no_light_watch"
LOG_DIR = "/data/starview/lights"
LOG_CAP_BYTES = 60_000_000
NET_PATH = os.path.join(os.path.dirname(os.path.realpath(__file__)), "assets", "traffic_light_nano128.onnx")

LOOK_S = 0.2               # a look at the road this often
STANDING_LOOK_S = 0.5      # ... while the van stands
CPU_SHARE = 0.12           # of one core; more -> fewer looks
NET_SHARE = 0.08           # ... and the network's own
NICE = 15                  # behind the sign reader and the wipers' watcher
ROOM_MB = 600              # free memory it wants to start with
FOCAL = {1344: 1141.5, 1928: 2648.0}   # the road camera's focal length by picture width (common/transformations/camera.py)

# (name, lowest (U, V), highest (U, V)) of a lit lamp, 128 = no color
COLORS = (("red", (90, 164), (134, 255)), ("orange", (0, 138), (100, 180)), ("green", (112, 0), (170, 100)))
OFFSET = {"red": -1, "orange": 0, "green": 1}   # the lamp's place in the head: red above, green below
LAMP_GAP_M = 0.33          # between two lamps of a head
MAX_LAMP = 26              # biggest lamp in color-plane pixels
MAX_BLOBS = 24

PRIOR_UP_M, PRIOR_UP_SPREAD_M = 3.8, 0.9   # how high a light usually hangs above the camera
UP_M = (1.9, 6.8)          # ... and what can still be one
RISE_PX = 4.0              # how well a height in the picture is known
STILL_PX, STILL_PART = 3.0, 0.03   # a standing thing stays this close to its own climb, and this part of its height in the picture
GATE_PX = 8.0
FIT_WINDOW_M = 40.0
FIT_MIN_M = 7.0
MIN_RISE = 22.0            # lower in the picture there are only far lights and the traffic's own
PLACE_M, PLACE_LOOKS, PLACE_OFF_PX = 22.0, 10, 4.0   # sure by its place alone: this far driven, this often seen, this close to its climb
FLASH_S = 6.0              # on and off again FLASHES times in this long: flashing
FLASHES = 3
LOST_LOOKS = 4             # a track not seen this many looks in a row is over
SURE = 0.35                # the network's score that makes a spot a light
NET_TRIES = 10
NET_FAR_M = 120.0          # not asked about spots farther than this, or farther to the side than SIDE_M
SIDE_M = 14.0              # lights farther to the side aren't ours
PASS_M = 4.0


def _cv2():
  import cv2
  return cv2


def blobs(uv: np.ndarray, bottom: int, top: int = 4) -> list:
  """Lamp-colored spots in the color plane (rows, cols, UV; half the picture's size) between two of its rows:
  [(color, col, row, pixels, strength)] in the full picture's pixels, strongest first."""
  cv2 = _cv2()
  part = np.array(uv[top:max(top + 1, bottom)])      # a copy: the camera writes on
  out = []
  for name, low, high in COLORS:
    mask = cv2.inRange(part, low, high)
    if not mask.any():
      continue
    for outline in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0]:
      x, y, w, h = cv2.boundingRect(outline)
      if max(w, h) > MAX_LAMP or max(w, h) > 2.6 * min(w, h) + 1:
        continue
      rows, cols = np.nonzero(mask[y:y + h, x:x + w])
      area = len(rows)
      if area < 0.4 * w * h:
        continue
      peak = part[y:y + h, x:x + w].reshape(-1, 2).astype(np.int16) - 128
      strength = int(np.abs(peak).sum(1).max())
      if area == 1 and strength < 60:
        continue
      out.append((name, 2 * (x + float(cols.mean())) + 0.5, 2 * (y + float(rows.mean()) + top) + 0.5, area, strength))
  out.sort(key=lambda b: -b[4])
  return out[:MAX_BLOBS]


class Track:
  """One lamp-colored spot followed over the way driven. Places are kept level with the ground (`Tracks.level`): how far
  right of straight ahead and how far above eye level, in pixels, whatever the van's nose does."""
  count = 0

  def __init__(self, blob, t: float, s: float, right: float, rise: float, gap: float):
    Track.count += 1
    self.id = Track.count
    self.color, self.col, self.row, self.pixels, self.strength = blob
    self.first_t = self.last_t = self.color_t = t
    self.looks, self.missed = 1, 0
    self.right = right
    self.history = [(s, rise + OFFSET[self.color] * gap)]   # (way, the head's middle above eye level)
    self.up, self.ahead, self.at, self.off = PRIOR_UP_M, 250.0, s, 0.0
    self.driven = 0.0        # how much way its place was fitted over
    self.score, self.tries, self.next_try = 0.0, 0, 2
    self.pending = None      # a new color waits for its second look
    self.colors = [(self.color, t)]
    self.sure = ""           # "net": the network saw a light, "place": it hangs like one
    self.pictured = set()
    self.back = []           # the times it came back after going dark
    self.flashing = False

  def distance(self, s: float) -> float:
    return self.ahead - (s - self.at)

  def fit(self, s: float, f: float) -> None:
    """Height above the camera and distance ahead from its climb: rise = f x up / ahead. A usual height (PRIOR_UP_M)
    is the start; the way driven corrects it."""
    h = np.array([(way - s, rise) for way, rise in self.history if s - way <= FIT_WINDOW_M and rise > 3])
    if not len(h):
      return
    back, rise = h[:, 0], h[:, 1]            # back <= 0: seen from farther away
    ahead = f * self.up / rise[-1]
    for _ in range(3):                       # rise x (ahead - back) = f x up, a pixel weighing 1 / distance
      w = 1.0 / (RISE_PX * np.maximum(ahead - back, 3.0)) ** 2
      a11, a12 = float((w * rise * rise).sum()), float(-(w * rise * f).sum())
      a22 = float((w * f * f).sum()) + 1.0 / PRIOR_UP_SPREAD_M ** 2
      b1, b2 = float((w * rise * rise * back).sum()), float(-(w * rise * back * f).sum()) + PRIOR_UP_M / PRIOR_UP_SPREAD_M ** 2
      det = a11 * a22 - a12 * a12
      if det <= 1e-12:
        return
      ahead, up = (b1 * a22 - b2 * a12) / det, (a11 * b2 - a12 * b1) / det
      if not 1.0 < ahead < 400.0:
        ahead, up = f * PRIOR_UP_M / rise[-1], PRIOR_UP_M
        break
    self.ahead, self.up, self.at = ahead, up, s
    self.driven = float(-back[0])
    self.off = float(np.sqrt(np.mean((rise - f * up / np.maximum(ahead - back, 1.0)) ** 2)))

  def possible(self) -> bool:
    """Hangs where a light can hang, and stands still."""
    return self.driven < FIT_MIN_M or (UP_M[0] <= self.up <= UP_M[1] and self.off <= STILL_PX + STILL_PART * self.history[-1][1])


class Tracks:
  def __init__(self, focal: float, width: int, height: int):
    self.f, self.width, self.height = focal, width, height
    self.center = width / 2
    self.pitch, self.roll = 0.0, 0.0
    self.tracks: list[Track] = []
    self.s = 0.0

  def aim(self, pitch: float, roll: float, yaw: float) -> None:
    """The camera's pitch (nose up +) and roll against the ground, its yaw against the van."""
    self.pitch, self.roll = pitch, roll
    self.center = self.width / 2 + self.f * math.tan(yaw)

  def horizon(self) -> float:
    return self.height / 2 + self.f * math.tan(self.pitch)

  def level(self, col: float, row: float) -> tuple[float, float]:
    """(right of straight ahead, above eye level) in pixels."""
    right = col - self.center
    return right, self.horizon() - row - math.tan(self.roll) * right

  def picture(self, right: float, rise: float) -> tuple[float, float]:
    return self.center + right, self.horizon() - rise - math.tan(self.roll) * right

  def step(self, found: list, t: float, moved: float, turned: float) -> list:
    """The next look's spots; `moved` m driven and `turned` rad (right +) since the last. Returns the tracks that ended."""
    self.s += moved
    level = [self.level(b[1], b[2]) for b in found]
    pairs = []
    for tr in self.tracks:
      now = max(tr.distance(self.s), 1.5)
      grow = (now + moved) / now
      gap = LAMP_GAP_M * self.f / now
      right, rise = tr.right * grow - self.f * turned, tr.history[-1][1] * grow
      tr.expect = (right, rise, gap)
      gate = GATE_PX + 0.1 * abs(rise) + 0.3 * self.f * abs(turned)
      side = gate + 0.05 * abs(right)
      for j, b in enumerate(found):
        dx, dy = level[j][0] - right, level[j][1] + OFFSET[b[0]] * gap - rise
        if abs(dx) <= side and abs(dy) <= gate:
          pairs.append((math.hypot(dx, dy) + (4 if b[0] != tr.color else 0), tr, j))
    pairs.sort(key=lambda p: p[0])
    used, taken = set(), set()
    for _, tr, j in pairs:
      if id(tr) in taken or j in used:
        continue
      taken.add(id(tr))
      used.add(j)
      self._seen(tr, found[j], level[j], t)
    ended = []
    for tr in self.tracks:
      if id(tr) not in taken:
        tr.missed += 1
        tr.pending = None
        tr.right = tr.expect[0]
        tr.history.append((self.s, tr.expect[1]))
        col, row = self.picture(tr.right, tr.expect[1])
        if tr.missed > LOST_LOOKS or not 0 <= col < self.width or row < 0 or tr.distance(self.s) < 2:
          ended.append(tr)
    self.tracks = [tr for tr in self.tracks if tr not in ended]
    for j, b in enumerate(found):
      if j not in used and len(self.tracks) < MAX_BLOBS and level[j][1] >= MIN_RISE:
        ahead = self.f * PRIOR_UP_M / level[j][1]
        tr = Track(b, t, self.s, level[j][0], level[j][1], LAMP_GAP_M * self.f / ahead)
        tr.fit(self.s, self.f)
        self.tracks.append(tr)
    return ended

  def _seen(self, tr: Track, b, level, t: float) -> None:
    if tr.missed:      # the places guessed meanwhile go
      del tr.history[-tr.missed:]
      tr.back = [x for x in tr.back if t - x <= FLASH_S] + [t]
    tr.flashing = sum(t - x <= FLASH_S for x in tr.back) >= FLASHES
    tr.missed = 0
    tr.looks += 1
    tr.last_t = t
    _, tr.col, tr.row, tr.pixels, tr.strength = b
    tr.right = level[0]
    tr.history.append((self.s, level[1] + OFFSET[b[0]] * tr.expect[2]))
    if b[0] == tr.color:
      tr.pending = None
    elif tr.pending and tr.pending[0] == b[0]:
      tr.color, tr.color_t, tr.pending = b[0], tr.pending[1], None
      tr.colors.append((tr.color, tr.color_t))
    else:
      tr.pending = (b[0], t)
    while len(tr.history) > 2 and self.s - tr.history[0][0] > FIT_WINDOW_M:
      tr.history.pop(0)
    if len(tr.history) > 300:      # standing: a few of one place are enough
      del tr.history[1:-1:2]
    tr.fit(self.s, self.f)

  def where(self, tr: Track) -> tuple[float, float]:
    """(m ahead of the camera, m to the right of straight ahead)"""
    ahead = tr.distance(self.s)
    return ahead, tr.right * ahead / self.f


class Net:
  """Is there a traffic light around this spot? A 96-pixel cut-out at 128 x 128."""
  SIZE, CUT = 128, 96
  LIGHT = 5 + 9      # COCO's "traffic light" after box and objectness

  def __init__(self, path: str = NET_PATH):
    cv2 = _cv2()
    cv2.setNumThreads(1)
    self.net = cv2.dnn.readNetFromONNX(path)
    grids = []
    for k in (8, 16, 32):
      y, x = np.mgrid[:self.SIZE // k, :self.SIZE // k]
      grids.append(np.column_stack([x.ravel(), y.ravel(), np.full(x.size, k)]))
    self.grid = np.concatenate(grids).astype(np.float32)

  def score(self, bgr: np.ndarray, col: float, row: float) -> float:
    """The best traffic light the network sees over (col, row) of a CUT x CUT picture."""
    cv2 = _cv2()
    image = cv2.resize(bgr, (self.SIZE, self.SIZE), interpolation=cv2.INTER_LINEAR)
    self.net.setInput(image.astype(np.float32).transpose(2, 0, 1)[None])
    r = self.net.forward()
    r = r.reshape(-1, r.shape[-1])
    k = self.SIZE / bgr.shape[0]
    middle = (r[:, :2] + self.grid[:, :2]) * self.grid[:, 2:]
    half = np.exp(np.clip(r[:, 2:4], -6, 6)) * self.grid[:, 2:] / 2 + 3
    over = (np.abs(middle[:, 0] - col * k) <= half[:, 0]) & (np.abs(middle[:, 1] - row * k) <= half[:, 1])
    return float((r[over, 4] * r[over, self.LIGHT]).max()) if over.any() else 0.0


class Beside:
  """The network in a thread of its own, one picture at a time: the looks don't wait for it. cv2 lets go of Python's lock
  while it works. It rests after each picture so that it stays under NET_SHARE of a core."""

  def __init__(self, net, share: float = NET_SHARE, cpu=time.thread_time, rest=time.sleep):
    self.net, self.share, self._cpu, self._rest = net, share, cpu, rest
    self.asked = 0
    self.cost = 0.0            # s of a core for one picture
    self._todo, self._done = queue.Queue(1), queue.Queue()
    self.busy = False
    threading.Thread(target=self._run, name="light-net", daemon=True).start()

  def ask(self, who: int, bgr: np.ndarray, col: float, row: float) -> None:
    self.busy = True
    self.asked += 1
    self._todo.put((who, bgr, col, row))

  def answers(self) -> list:
    """[(who, score, picture)] since the last call."""
    out = []
    while True:
      try:
        out.append(self._done.get_nowait())
      except queue.Empty:
        return out

  def _run(self) -> None:
    while True:
      who, bgr, col, row = self._todo.get()
      start = self._cpu()
      try:
        score = self.net.score(bgr, col, row)
      except Exception:        # an odd picture: no answer is a "no"
        score = 0.0
      used = max(self._cpu() - start, 0.0)
      self.cost = used if not self.cost else self.cost + 0.2 * (used - self.cost)
      self._done.put((who, score, bgr))
      self._rest(used / self.share - used)
      self.busy = False


class Frame:
  """One NV12 picture of the road camera; only the parts that are looked at are read."""

  def __init__(self, data: np.ndarray, width: int, height: int, stride: int, uv_offset: int):
    self.width, self.height = width, height
    self.y = data[:stride * height].reshape(height, stride)[:, :width]
    self.uv = data[uv_offset:uv_offset + stride * (height // 2)].reshape(height // 2, stride)[:, :width].reshape(height // 2, width // 2, 2)

  def cut(self, col: float, row: float, size: int) -> tuple[np.ndarray, float, float]:
    """(BGR picture of size x size around a place, that place in it)"""
    cv2 = _cv2()
    x = int(min(max(col - size / 2, 0), self.width - size)) & ~1
    y = int(min(max(row - size / 2, 0), self.height - size)) & ~1
    luma = np.ascontiguousarray(self.y[y:y + size, x:x + size])
    chroma = np.ascontiguousarray(self.uv[y // 2:(y + size) // 2, x // 2:(x + size) // 2])
    return cv2.cvtColorTwoPlane(luma, chroma, cv2.COLOR_YUV2BGR_NV12), col - x, row - y


class Store:
  """The day's lines and cut-outs; the oldest go past LOG_CAP_BYTES."""

  def __init__(self, folder: str | None = None, cap: int = LOG_CAP_BYTES, event=None):
    self.folder, self.cap, self.event = folder or LOG_DIR, cap, event or (lambda name, **kw: None)
    self.n = 0

  def _day(self, wall: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(wall))

  def line(self, rec: dict, wall: float, log: bool = False) -> None:
    rec = {"t": round(wall, 2), **rec}
    try:
      os.makedirs(self.folder, exist_ok=True)
      with open(os.path.join(self.folder, self._day(wall) + ".jsonl"), "a") as f:
        f.write(json.dumps(rec, separators=(",", ":")) + "\n")
    except OSError:
      pass
    if log:
      self.event("starview.light", **rec)
    self.n += 1
    if self.n % 500 == 1:
      self.trim()

  def picture(self, name: str, bgr: np.ndarray, wall: float) -> None:
    cv2 = _cv2()
    try:
      folder = os.path.join(self.folder, self._day(wall))
      os.makedirs(folder, exist_ok=True)
      ok, jpg = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 85])
      if ok:
        with open(os.path.join(folder, time.strftime("%H%M%S", time.localtime(wall)) + "-" + name + ".jpg"), "wb") as f:
          f.write(jpg.tobytes())
    except (OSError, cv2.error):
      pass

  def trim(self) -> None:
    files = []
    for root, _, names in os.walk(self.folder):
      for n in names:
        path = os.path.join(root, n)
        try:
          st = os.stat(path)
        except OSError:
          continue
        files.append((st.st_mtime, st.st_size, path))
    total = sum(f[1] for f in files)
    for _, size, path in sorted(files)[:-1]:
      if total <= self.cap:
        break
      try:
        os.unlink(path)
        total -= size
      except OSError:
        pass


class Watcher:
  """Looks, follows, confirms, writes down."""

  def __init__(self, store: Store, net, focal: float, width: int, height: int):
    self.store, self.net = store, net
    self.tracks = Tracks(focal, width, height)
    self.last_t = self.heading = None
    self.last_line = -math.inf
    self.looks = 0

  def look(self, frame: Frame, t: float, wall: float, v: float, heading: float | None = None, car: dict | None = None) -> None:
    """One picture. `heading` in rad, right +; the camera's aim is already set (`tracks.aim`)."""
    dt = 0.0 if self.last_t is None else min(max(t - self.last_t, 0.0), 1.5)
    self.last_t = t
    moved = max(v, 0.0) * dt
    turned = 0.0 if heading is None or self.heading is None else math.remainder(heading - self.heading, math.tau)
    self.heading = heading
    self.looks += 1
    tracks = self.tracks
    bottom = int(min(max(tracks.horizon() - 3, 40), frame.height - 2)) // 2
    ended = tracks.step(blobs(frame.uv, bottom), t, moved, turned)
    self._confirm(frame, wall, t, v, car)
    for tr in ended:
      self._end(tr, wall, t, v, car)
    for tr in tracks.tracks:
      if tr.sure and tr.possible() and not tr.missed and (tr.color, len(tr.colors)) not in tr.pictured:
        self._news(tr, frame, wall, t, v, car)
    if t - self.last_line >= 1.0 and any(tr.sure and tr.possible() for tr in tracks.tracks):
      self.last_line = t
      self.store.line({"e": "see", "v": round(v, 1), "way": round(tracks.s, 1), "s": [self._short(tr) for tr in self.lights()], **(car or {})}, wall)

  def lights(self) -> list:
    """The confirmed ones, nearest first."""
    return sorted((tr for tr in self.tracks.tracks if tr.sure and tr.possible()), key=lambda tr: self.tracks.where(tr)[0])

  def _short(self, tr: Track) -> list:
    ahead, side = self.tracks.where(tr)
    return [tr.id, tr.color[0] + ("*" if tr.flashing else ""), round(ahead), round(side, 1), round(tr.up, 1), round(tr.score, 2)]

  def _more(self, tr: Track) -> dict:
    return {"way": round(self.tracks.s, 1), **({"flash": 1} if tr.flashing else {})}

  def _confirm(self, frame: Frame, wall: float, t: float, v: float, car: dict | None) -> None:
    """By its place, or by the network: one spot at a time, the one that waits longest for it."""
    for tr in self.tracks.tracks:
      if not tr.sure and tr.driven >= PLACE_M and tr.looks >= PLACE_LOOKS and tr.off <= PLACE_OFF_PX and tr.possible():
        tr.sure = "place"
    if self.net is None:
      return
    beside = isinstance(self.net, Beside)
    if beside:
      for who, score, bgr in self.net.answers():
        tr = next((tr for tr in self.tracks.tracks if tr.id == who), None)
        if tr is not None:       # still there
          self._answer(tr, score, bgr, wall, v)
      if self.net.busy:
        return
    due = [tr for tr in self.tracks.tracks if tr.sure != "net" and not tr.missed and tr.tries < NET_TRIES and tr.looks >= tr.next_try and
           tr.possible() and self._near(tr)]
    if not due:
      return
    tr = min(due, key=lambda x: (x.tries, -x.strength))
    bgr, col, row = frame.cut(tr.col, tr.row, Net.CUT)
    if beside:
      self.net.ask(tr.id, bgr, col, row)
    else:
      self._answer(tr, self.net.score(bgr, col, row), bgr, wall, v)

  def _near(self, tr: Track) -> bool:
    ahead, side = self.tracks.where(tr)
    return ahead <= NET_FAR_M and abs(side) <= SIDE_M

  def _answer(self, tr: Track, score: float, bgr: np.ndarray, wall: float, v: float) -> None:
    tr.tries += 1
    tr.next_try = tr.looks + 1 + tr.tries
    tr.score = max(tr.score, score)
    if tr.score >= SURE:
      tr.sure = "net"
    if tr.tries == NET_TRIES and not tr.sure and tr.driven >= FIT_MIN_M and tr.possible():
      # hangs like a light and has its color, but the network says no: keep one picture to see who is right
      self.store.picture(f"{tr.id}-no-{tr.color}", bgr, wall)
      self.store.line({"e": "no", "id": tr.id, "c": tr.color, "l": self._short(tr), "v": round(v, 1)}, wall)

  def _news(self, tr: Track, frame: Frame, wall: float, t: float, v: float, car: dict | None) -> None:
    first = not tr.pictured
    tr.pictured.add((tr.color, len(tr.colors)))
    ahead, side = self.tracks.where(tr)
    rec = {"e": "light" if first else "color", "id": tr.id, "c": tr.color, "m": round(ahead), "side": round(side, 1),
           "up": round(tr.up, 1), "by": tr.sure, "score": round(tr.score, 2), "v": round(v, 1), **self._more(tr), **(car or {})}
    if not first:
      rec["was"] = tr.colors[-2][0]
      rec["after"] = round(tr.color_t - tr.colors[-2][1], 1)
    self.store.line(rec, wall - (t - tr.color_t if not first else 0.0), log=True)
    self.store.picture(f"{tr.id}-{tr.color}", frame.cut(tr.col, tr.row, 64)[0], wall)

  def _end(self, tr: Track, wall: float, t: float, v: float, car: dict | None) -> None:
    if not tr.pictured:
      if tr.looks >= 12 and tr.driven >= FIT_MIN_M and tr.possible():      # hung there like a light but was never sure: to count what is missed
        self.store.line({"e": "maybe", "l": self._short(tr), "looks": tr.looks, "off": round(tr.off, 1), "v": round(v, 1), **self._more(tr)}, wall)
      return
    ahead, side = self.tracks.where(tr)
    self.store.line({"e": "gone", "id": tr.id, "c": tr.color, "for": round(tr.last_t - tr.color_t, 1), "m": round(ahead), "side": round(side, 1),
                     "up": round(tr.up, 1), "by": tr.sure, "score": round(tr.score, 2), "v": round(v, 1), **self._more(tr), **(car or {})},
                    wall, log=True)


class Pace:
  """How long to wait after a look so that all of it stays under CPU_SHARE of a core."""

  def __init__(self, cpu=time.thread_time):
    self.cpu = cpu
    self.last = cpu()
    self.cost = 0.0

  def after(self, standing: bool) -> float:
    now = self.cpu()
    self.cost += 0.1 * (max(now - self.last, 0.0) - self.cost)
    self.last = now
    return max(STANDING_LOOK_S if standing else LOOK_S, self.cost / CPU_SHARE)


def off() -> bool:
  return os.path.exists(OFF_FLAG)


def supervisor(popen=None, log=None):
  """starviewd's side: runs this file as its own process while it is wanted (auto_wipers.Supervisor)."""
  from openpilot.starpilot.system.starview import auto_wipers

  class Supervisor(auto_wipers.Supervisor):
    MODULE = "openpilot.starpilot.system.starview.light_watch"
    NAME = "light watch"

    @staticmethod
    def folder() -> str:
      return LOG_DIR

  return Supervisor(popen, log)


def free_mb() -> float:
  try:
    with open("/proc/meminfo") as f:
      return next(float(line.split()[1]) / 1024 for line in f if line.startswith("MemAvailable"))
  except (OSError, StopIteration, ValueError):
    return math.inf


def _configure_process() -> None:
  try:
    with open("/proc/self/oom_score_adj", "w") as f:
      f.write("1000")
  except OSError:
    pass
  try:
    from openpilot.common.realtime import drop_realtime, set_core_affinity
    from openpilot.starpilot.vision_cpu import LITTLE_CORES
    drop_realtime()
    set_core_affinity(list(LITTLE_CORES))
  except Exception:
    pass


def run() -> None:
  import openpilot.cereal.messaging as messaging
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal.visionipc import VisionStreamType
  from openpilot.common.swaglog import cloudlog
  _configure_process()
  store = Store(event=cloudlog.event)
  try:
    if (free := free_mb()) < ROOM_MB:
      raise MemoryError(f"{free:.0f} MB free")
    net = Beside(Net())
  except Exception as e:      # no room, no picture library, or it can't read the network: say so once, do nothing
    store.line({"e": "cannot", "why": f"{type(e).__name__}: {e}"[:300]}, time.time(), log=True)  # noqa: TID251  log time is wall clock
    parent = os.getppid()
    while not off() and os.getppid() == parent:
      time.sleep(10)
    return
  _run(messaging, VisionIpcClient, VisionStreamType, store, net)


def aim(tracks: Tracks, motion, calibration) -> float | None:
  """Points `tracks` the way the camera points now; the van's heading (rad, right +), None without a good pose."""
  o = motion.orientationNED
  rpy = list(calibration.rpyCalib) if calibration is not None else []
  yaw = float(rpy[2]) if len(rpy) == 3 else 0.0
  if not o.valid:
    tracks.aim(-float(rpy[1]) if len(rpy) == 3 else 0.0, 0.0, yaw)
    return None
  tracks.aim(float(o.y), float(o.x), yaw)
  return float(o.z)


def _car(sm) -> dict:
  """What the driver and openpilot were doing, for the lines."""
  cs = sm["carState"]
  out = {}
  if cs.brakePressed:
    out["brake"] = 1
  if cs.gasPressed:
    out["gas"] = 1
  if sm["carControl"].longActive:
    out["op"] = 1
  if cs.leftBlinker != cs.rightBlinker:
    out["blinker"] = "L" if cs.leftBlinker else "R"
  return out


def _run(messaging, VisionIpcClient, VisionStreamType, store: Store, net) -> None:
  sm = messaging.SubMaster(["carState", "carControl", "deviceMotion", "extrinsicsCalibration"])
  pace = Pace()
  parent = os.getppid()
  client = watcher = None
  checked = told = -math.inf
  wait = LOOK_S
  while True:
    time.sleep(wait)
    wait = LOOK_S
    now = time.monotonic()
    if now - checked > 5:
      checked = now
      if off() or os.getppid() != parent:      # switched off, or starviewd is gone
        return
    if watcher is not None and now - told > 60:      # how it keeps up on this comma
      told = now
      store.line({"e": "alive", "looks": watcher.looks, "ms": round(pace.cost * 1000, 1), "cpu": round(time.process_time(), 1),
                  "nets": getattr(net, "asked", 0), "net_ms": round(getattr(net, "cost", 0.0) * 1000, 1)}, time.time())  # noqa: TID251
    if client is None or not client.is_connected():
      if VisionStreamType.VISION_STREAM_NARROW_ROAD not in VisionIpcClient.available_streams("camerad", block=False):
        wait = 1.0
        continue
      client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
      if not client.connect(False):
        client, wait = None, 0.5
        continue
    buf = client.recv(100)
    if buf is None:
      continue
    width, height, stride, uv_offset = int(client.width), int(client.height), int(client.stride), int(client.uv_offset)
    if width not in FOCAL:
      store.line({"e": "cannot", "why": f"camera {width} x {height}"}, time.time())  # noqa: TID251
      return
    data = np.frombuffer(buf.data, dtype=np.uint8)
    if stride < width or data.size < uv_offset + stride * (height // 2):
      continue
    if watcher is None:
      watcher = Watcher(store, net, FOCAL[width], width, height)
    sm.update(0)
    if not sm.seen["carState"] or not sm.seen["deviceMotion"]:
      continue
    v = float(sm["carState"].vEgo)
    heading = aim(watcher.tracks, sm["deviceMotion"], sm["extrinsicsCalibration"] if sm.seen["extrinsicsCalibration"] else None)
    watcher.look(Frame(data, width, height, stride, uv_offset), time.monotonic(), time.time(), v, heading, _car(sm))  # noqa: TID251
    wait = pace.after(v < 0.3)


def main() -> None:
  try:
    os.nice(max(0, NICE - os.getpriority(os.PRIO_PROCESS, 0)))
  except (AttributeError, OSError):
    pass
  run()


if __name__ == "__main__":
  sys.exit(main())
