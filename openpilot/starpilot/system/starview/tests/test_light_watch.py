"""Traffic lights, watching only (light_watch.py, patch 149): a made-up street in the camera's own picture format."""
import json
import math
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("cv2")

from openpilot.starpilot.system.starview import light_watch as lw

W, H, F = 1344, 760, 1141.5
LAMP = {"red": (110, 200, 120), "orange": (66, 154, 170), "green": (130, 66, 150)}   # U, V, Y as the camera gives them


def picture(lamps, pitch=0.0, roll=0.0, sky=(130, 120, 150)):
  """NV12 with lamps [(color, m ahead, m right, m above the camera, size in m)]; the ground's horizon by pitch."""
  data = np.empty(W * H * 3 // 2, np.uint8)
  data[:W * H] = sky[2]
  uv = data[W * H:].reshape(H // 2, W // 2, 2)
  uv[:] = sky[:2]
  for color, ahead, right, up, size in lamps:
    if ahead < 1.5 or color is None:
      continue
    x = F * right / ahead
    col, row = W / 2 + x, H / 2 + F * math.tan(pitch) - F * up / ahead - math.tan(roll) * x
    r = max(1, round(F * size / ahead / 4))
    a, b = round(row / 2), round(col / 2)
    if r < a < H // 2 - r and r < b < W // 2 - r:
      uv[a - r:a + r + 1, b - r:b + r + 1] = LAMP[color][:2] if color in LAMP else color
  return lw.Frame(data, W, H, W, W * H)


class Eye:
  """A network that knows where the made-up lights are not needed: says what the test wants."""
  def __init__(self, score=0.7):
    self.said, self.asked = score, 0

  def score(self, bgr, col, row):
    self.asked += 1
    assert bgr.shape == (lw.Net.CUT, lw.Net.CUT, 3) and 0 <= col < lw.Net.CUT and 0 <= row < lw.Net.CUT
    return self.said


def drive(folder, lamps, seconds=8.0, v=11.0, look=0.2, eye=None, tilt=lambda t: 0.0, speed=None, turn=0.0, roll=0.0):
  """Drives at the lamps: `lamps(t, way)` -> the picture's list. Returns (watcher, the day's lines)."""
  events = []
  w = lw.Watcher(lw.Store(str(folder), event=lambda name, **kw: events.append((name, kw))), eye or Eye(), F, W, H)
  way, t, heading = 0.0, 0.0, 0.3
  while t < seconds:
    now = speed(t) if speed else v
    w.tracks.aim(tilt(t), roll, 0.0)
    w.look(picture(lamps(t, way), tilt(t), roll), 100 + t, 1_790_000_000 + t, now, heading)
    t += look
    way += (speed(t) if speed else v) * look
    heading += turn * look
  w.events = events
  lines = [json.loads(x) for f in sorted(folder.glob("*.jsonl")) for x in f.read_text().splitlines()]
  return w, lines


def kinds(lines, kind):
  return [x for x in lines if x["e"] == kind]


def test_a_light_turning_orange_then_red_ahead(tmp_path):
  def light(t, way):
    color, up = ("green", 3.27) if t < 2 else ("orange", 3.6) if t < 5 else ("red", 3.93)
    return [(color, 90 - way, -2.0, up, 0.3)]
  w, lines = drive(tmp_path, light, seconds=6.6)
  first, *changes = kinds(lines, "light") + kinds(lines, "color")
  assert first["c"] == "green" and first["by"] == "net"
  assert [(c["was"], c["c"]) for c in changes] == [("green", "orange"), ("orange", "red")]
  for c, at in zip(changes, (2.0, 5.0), strict=True):
    assert c["t"] - 1_790_000_000 == pytest.approx(at, abs=0.21)      # the change itself, not its second look
    assert c["m"] == pytest.approx(90 - 11 * (at + 0.2), rel=0.15)
  assert changes[1]["after"] == pytest.approx(3.0, abs=0.3)
  assert len({x["id"] for x in lines if "id" in x}) == 1
  assert [n for n, _ in w.events] == ["starview.light"] * 3              # the drive's log gets the changes, not every second
  assert len(list(tmp_path.glob("*/*.jpg"))) == 3


def test_the_nose_going_up_and_down_does_not_move_the_light(tmp_path):
  def tilt(t):
    return 0.014 * math.sin(t)       # +- 0.8 degrees: 16 pixels, as gas and brake do it
  w, lines = drive(tmp_path, lambda t, way: [("red", 80 - way, 3.0, 3.4 + lw.LAMP_GAP_M, 0.3)], seconds=5.0, tilt=tilt)
  see = kinds(lines, "see")
  assert len({s[0] for x in see for s in x["s"]}) == 1
  for x in see:          # a usual height at first, its own after some way
    assert x["s"][0][2] == pytest.approx(80 - x["way"], rel=0.25 if x["way"] < 25 else 0.12)
  assert see[-1]["s"][0][4] == pytest.approx(3.4, abs=0.4)


def test_rolling_and_turning_keep_the_light(tmp_path):
  w, lines = drive(tmp_path, lambda t, way: [("red", 70 - way, -9.0, 3.8, 0.3)], seconds=3.5, roll=0.03)
  assert kinds(lines, "see")[-1]["s"][0][3] == pytest.approx(-9.0, abs=1.5)

  def turning(t, way):      # standing at the light while the picture swings by with the heading
    a = 0.12 * t
    return [("red", 40.0, 40 * math.tan(0.2 - a), 3.8, 0.3)]
  w, lines = drive(tmp_path / "turn", turning, seconds=3.0, v=0.0, turn=0.12)
  assert len({x["id"] for x in lines if "id" in x}) == 1


def test_a_car_ahead_is_not_a_light(tmp_path):
  """A tall van's own lamps ride along at one place in the picture: even if the network takes it for a light, not for long."""
  w, lines = drive(tmp_path, lambda t, way: [("red", 25.0, 0.8, 1.7, 0.2), ("red", 25.0, -0.8, 1.7, 0.2)], seconds=6.0, eye=Eye(0.0))
  assert not kinds(lines, "light")
  w, lines = drive(tmp_path / "b", lambda t, way: [("red", 25.0, 0.8, 1.7, 0.2)], seconds=6.0)
  first = kinds(lines, "light")[0]["id"]
  assert max(x["way"] for x in kinds(lines, "see") if any(s[0] == first for s in x["s"])) < 15


def test_at_night_its_place_is_enough(tmp_path):
  w, lines = drive(tmp_path, lambda t, way: [("red", 85 - way, 1.0, 3.6, 0.3)], seconds=5.0, eye=Eye(0.05))
  light, = kinds(lines, "light")
  assert light["by"] == "place" and light["way"] >= lw.PLACE_M - 3
  w, lines = drive(tmp_path / "standing", lambda t, way: [("red", 40.0, 1.0, 3.6, 0.3)], seconds=5.0, v=0.0, eye=Eye(0.05))
  assert not kinds(lines, "light")           # standing, nothing says how high it hangs


def test_a_lamp_too_high_or_too_low_is_none(tmp_path):
  for up in (9.0, 1.2):
    w, lines = drive(tmp_path / str(up), lambda t, way, up=up: [("orange", 80 - way, 5.0, up, 0.3)], seconds=5.0, eye=Eye(0.0))
    assert not kinds(lines, "light"), up


def test_a_flashing_arrow_is_marked(tmp_path):
  """Orange, dark, orange, dark: may turn after yielding. Not a light about to turn red."""
  w, lines = drive(tmp_path, lambda t, way: [("orange" if t % 1.0 < 0.55 else None, 60 - way, -4.0, 3.6, 0.3)], seconds=8.0, v=5.0)
  assert len({x["id"] for x in lines if "id" in x}) == 1
  assert any(s[1] == "o*" for x in kinds(lines, "see") for s in x["s"])
  steady, lines = drive(tmp_path / "steady", lambda t, way: [("orange", 60 - way, -4.0, 3.6, 0.3)], seconds=8.0, v=5.0)
  assert not any("*" in s[1] for x in kinds(lines, "see") for s in x["s"])


def test_went_past_it_on_red(tmp_path):
  w, lines = drive(tmp_path, lambda t, way: [("orange" if t < 2.5 else "red", 60 - way, 1.0, 3.7, 0.3)], seconds=7.0)
  gone, = kinds(lines, "gone")
  assert gone["c"] == "red" and gone["m"] < 20 and gone["v"] == 11.0


def test_what_was_never_sure_is_counted(tmp_path):
  w, lines = drive(tmp_path, lambda t, way: [("red", 27 - way, 1.0, 3.8, 0.3)], seconds=5.0, v=6.0, eye=Eye(0.05))
  maybe, = kinds(lines, "maybe")
  assert maybe["l"][1] == "r" and maybe["l"][5] == 0.05 and not kinds(lines, "light")


def test_only_lamp_colors_and_lamp_sizes():
  frame = picture([("red", 40, 0, 3.6, 0.3), ("green", 50, 6, 3.6, 0.3), ("orange", 60, -6, 3.6, 0.3)])
  found = lw.blobs(frame.uv, H // 4)
  assert sorted(b[0] for b in found) == ["green", "orange", "red"]
  big = picture([])
  big.uv[60:110, 100:180] = LAMP["green"][:2]             # a highway sign
  big.uv[60:62, 300:360] = LAMP["orange"][:2]             # a strip of light
  assert lw.blobs(big.uv, H // 4) == []
  for sky in ((130, 120, 150), (150, 118, 120), (118, 124, 60)):   # clouds, blue sky, trees
    assert lw.blobs(picture([], sky=sky).uv, H // 4) == []


def test_a_wall_of_lamps_stays_cheap(tmp_path):
  rng = np.random.default_rng(1)
  lamps = [(rng.choice(["red", "orange", "green"]), 60.0, float(x), float(u), 0.3) for x in range(-30, 30, 2) for u in (3, 5, 7)]
  w, _ = drive(tmp_path, lambda t, way: lamps, seconds=2.0)
  assert len(w.tracks.tracks) <= lw.MAX_BLOBS


def test_the_network_reads_the_shipped_file():
  import cv2
  net = lw.Net()
  empty = np.full((96, 96, 3), (190, 170, 150), np.uint8)
  assert net.score(empty, 48, 48) < 0.1
  light = empty.copy()                      # a drawn one: black head, three lamps, the orange lit, on a wire
  cv2.line(light, (0, 18), (95, 14), (60, 60, 60), 1)
  cv2.rectangle(light, (40, 24), (56, 72), (25, 30, 30), -1)
  for y, color in ((32, (30, 30, 60)), (48, (40, 180, 255)), (64, (40, 60, 30))):
    cv2.circle(light, (48, y), 6, color, -1)
  assert net.score(light, 48, 48) > lw.SURE


class Later(Eye):
  """The network as the comma has it: the test says when it is done."""
  def __init__(self, score=0.7):
    super().__init__(score)
    self.go = threading.Event()

  def score(self, bgr, col, row):
    assert self.go.wait(10)
    return super().score(bgr, col, row)


def wait_for(what):
  for _ in range(1000):
    if what():
      return True
    time.sleep(0.005)
  return False


def test_the_looks_dont_wait_for_the_network(tmp_path):
  """A light turning orange while the network is still at its first picture: the color's own time is kept."""
  eye, rests = Later(), []
  net = lw.Beside(eye, cpu=iter([0.0, 0.15] * 99).__next__, rest=rests.append)
  w = lw.Watcher(lw.Store(str(tmp_path)), net, F, W, H)
  for i in range(30):
    t = i * 0.2
    if i == 20:
      assert net.asked == 1 and net.busy and [tr.sure for tr in w.tracks.tracks] == ["place"]      # 4 s of looks without it
      eye.go.set()
      assert wait_for(lambda: not net.busy)
    w.tracks.aim(0.0, 0.0, 0.0)
    w.look(picture([("green" if t < 3 else "orange", 90 - 2.2 * i, -2.0, 3.27 if t < 3 else 3.6, 0.3)]), 100 + t, 1_790_000_000 + t, 11.0, 0.3)
  track, = w.tracks.tracks
  assert track.sure == "net" and [c for c, _ in track.colors] == ["green", "orange"] and track.colors[1][1] == pytest.approx(103.0, abs=0.01)
  assert rests[0] == pytest.approx(0.15 / lw.NET_SHARE - 0.15) and net.cost == pytest.approx(0.15)


def test_an_answer_for_a_spot_that_is_gone_and_a_broken_network(tmp_path):
  class Broken(Eye):
    def score(self, bgr, col, row):
      raise ValueError("odd picture")
  net = lw.Beside(Broken(), rest=lambda s: None)
  w = lw.Watcher(lw.Store(str(tmp_path)), net, F, W, H)
  for i in range(4):
    w.look(picture([("red", 60 - 2.2 * i, 1.0, 3.9, 0.3)]), 100 + i * 0.2, 1.79e9 + i, 11.0, 0.3)
    assert wait_for(lambda: not net.busy)
  assert net.asked >= 1
  w.tracks.tracks.clear()
  w.look(picture([]), 101.0, 1.79e9 + 5, 11.0, 0.3)
  assert not w.tracks.tracks and not w.lights()


def test_the_network_is_asked_only_near_our_way(tmp_path):
  for side, asked in ((3.0, True), (-20.0, False)):
    eye = Eye()
    drive(tmp_path / str(side), lambda t, way, side=side: [("red", 60 - way, side, 3.9, 0.3)], seconds=2.0, eye=eye)
    assert bool(eye.asked) is asked


def test_it_paces_itself():
  clock = {"cpu": 0.0}
  pace = lw.Pace(cpu=lambda: clock["cpu"])
  assert pace.after(False) == lw.LOOK_S and pace.after(True) == lw.STANDING_LOOK_S
  for _ in range(60):
    clock["cpu"] += 0.09
    wait = pace.after(False)
  assert 0.09 / wait == pytest.approx(lw.CPU_SHARE, rel=0.05)


def test_the_folder_stays_small(tmp_path):
  import os
  store = lw.Store(str(tmp_path), cap=3000)
  for day in range(5):
    path = tmp_path / f"2026-01-0{day + 1}"
    path.mkdir()
    (path / "a.jpg").write_bytes(b"x" * 1000)
    os.utime(path / "a.jpg", (1000 + day, 1000 + day))
  store.trim()
  assert sorted(p.parent.name for p in tmp_path.glob("*/a.jpg")) == ["2026-01-03", "2026-01-04", "2026-01-05"]


def test_aim():
  tracks = lw.Tracks(F, W, H)
  motion = SimpleNamespace(orientationNED=SimpleNamespace(x=0.03, y=0.01, z=1.2, valid=True))
  assert lw.aim(tracks, motion, SimpleNamespace(rpyCalib=[0.0, -0.003, 0.02])) == 1.2
  assert tracks.horizon() == pytest.approx(H / 2 + F * math.tan(0.01)) and tracks.center == pytest.approx(W / 2 + F * math.tan(0.02))
  col, row = tracks.picture(*tracks.level(300.0, 200.0))
  assert (col, row) == (pytest.approx(300.0), pytest.approx(200.0))
  motion.orientationNED.valid = False
  assert lw.aim(tracks, motion, SimpleNamespace(rpyCalib=[0.0, -0.003, 0.02])) is None
  assert tracks.horizon() == pytest.approx(H / 2 + F * math.tan(0.003))
  assert lw.aim(tracks, motion, None) is None


def test_it_only_watches():
  """Nothing here can reach the driving: no publisher, no param, no file outside its own folder."""
  source = open(lw.__file__).read()
  for word in ("PubMaster", "pub_sock", "Params", ".send(", "/dev/shm", "put_bool"):
    assert word not in source, word
  import re
  assert set(re.findall(r'"(/data/[^"]*)"', source)) == {"/data/starview/no_light_watch", "/data/starview/lights"}


def test_starviewd_runs_it_only_while_driving(monkeypatch):
  from openpilot.starpilot.system.starview import starviewd
  asked = []
  sup = SimpleNamespace(tick=lambda want, now: asked.append(want), stop=lambda: asked.append("stop"))
  monkeypatch.setattr(lw, "supervisor", lambda log=None: sup)
  hub = SimpleNamespace(started=True, _replaying=lambda: False)
  for started, replaying, off, want in ((True, False, False, True), (False, False, False, False), (True, True, False, False), (True, False, True, False)):
    asked.clear()
    hub.started, hub._replaying = started, lambda r=replaying: r
    monkeypatch.setattr(lw, "off", lambda o=off: o)
    starviewd.light_watch_thread(hub, period=0, rounds=1)
    assert asked == [want, "stop"]


def test_its_own_process(tmp_path, monkeypatch):
  started = []
  monkeypatch.setattr(lw, "LOG_DIR", str(tmp_path))
  proc = SimpleNamespace(poll=lambda: None, terminate=lambda: started.append("end"), wait=lambda timeout: 0)
  sup = lw.supervisor(popen=lambda cmd, **kw: started.append(cmd) or proc)
  sup.tick(True, 0.0)
  assert started[0][-2:] == ["-m", "openpilot.starpilot.system.starview.light_watch"] and (tmp_path / "process.log").exists()
  sup.tick(False, 1.0)
  assert started[-1] == "end"


def test_the_loop_on_a_made_up_camera(tmp_path, monkeypatch):
  """The process's own loop: waits for the camera, reads the pose and the car, writes, and stops when switched off."""
  way = {"m": 0.0, "n": 0}

  class Client:
    width, height, stride, uv_offset = W, H, W, W * H

    def __init__(self, name, stream, conflate):
      assert (name, stream, conflate) == ("camerad", 7, True)
      self.up = False

    @staticmethod
    def available_streams(name, block):
      way["n"] += 1
      return [7] if way["n"] > 1 else []

    def connect(self, block):
      self.up = True
      return True

    def is_connected(self):
      return self.up

    def recv(self, timeout):
      way["m"] += 2.2
      return SimpleNamespace(data=memoryview(np.concatenate([picture([("red", 70 - way["m"], 1.0, 3.8, 0.3)]).y.ravel(), self.color()])))

    @staticmethod
    def color():
      return picture([("red", 70 - way["m"], 1.0, 3.8, 0.3)]).uv.ravel()

  clock = {"t": 50.0}
  monkeypatch.setattr(lw, "time", SimpleNamespace(sleep=lambda s: clock.update(t=clock["t"] + s), monotonic=lambda: clock["t"],
                                                  time=lambda: 1.79e9 + clock["t"],
                                                  process_time=lambda: 0.0, thread_time=lambda: 0.0, strftime=lw.time.strftime, localtime=lw.time.localtime))
  monkeypatch.setattr(lw, "off", lambda: clock["t"] > 60)
  messages = {"carState": SimpleNamespace(vEgo=11.0, brakePressed=True, gasPressed=False, leftBlinker=True, rightBlinker=False),
              "carControl": SimpleNamespace(longActive=True),
              "deviceMotion": SimpleNamespace(orientationNED=SimpleNamespace(x=0.0, y=0.0, z=0.0, valid=True)),
              "extrinsicsCalibration": SimpleNamespace(rpyCalib=[0.0, 0.0, 0.0])}

  class Sub(dict):
    seen = dict.fromkeys(messages, True)

    def update(self, timeout):
      assert timeout == 0
  messaging = SimpleNamespace(SubMaster=lambda names: Sub({k: messages[k] for k in names}))
  lw._run(messaging, Client, SimpleNamespace(VISION_STREAM_NARROW_ROAD=7), lw.Store(str(tmp_path)), Eye())
  lines = [json.loads(x) for x in next(tmp_path.glob("*.jsonl")).read_text().splitlines()]
  light = kinds(lines, "light")[0]
  assert light["c"] == "red" and light["brake"] == light["op"] == 1 and light["blinker"] == "L"
  assert kinds(lines, "gone") and kinds(lines, "alive")


def test_no_room_or_no_library_says_so_once(tmp_path, monkeypatch):
  store = lw.Store(str(tmp_path))
  monkeypatch.setattr(lw, "Store", lambda event=None: store)
  monkeypatch.setattr(lw, "_configure_process", lambda: None)
  monkeypatch.setattr(lw, "free_mb", lambda: 100.0)
  monkeypatch.setattr(lw, "off", lambda: True)
  monkeypatch.setattr(lw, "_run", lambda *a: pytest.fail("must not run"))
  lw.run()
  line, = [json.loads(x) for x in next(tmp_path.glob("*.jsonl")).read_text().splitlines()]
  assert line["e"] == "cannot" and "100 MB" in line["why"]
