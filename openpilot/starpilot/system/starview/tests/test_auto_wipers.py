"""Automatic wipers, watch only (starview/auto_wipers.py, fork patch 98): the blade seen by the road camera, the glass
getting wet, what it would do, its log, and starviewd running it only while openpilot is started. Synthetic pictures
only (no drive data)."""
import json
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.starpilot.system.starview import auto_wipers as aw

FPS = 20


def blade_means(n_frames, cycle_s, up_dips, down_dips, base=50.0, start_s=1.0):
  """Region means (top, bottom, left, middle, right) for wipers going every cycle_s: each entry of up_dips /
  down_dips is (frame offset in the cycle, {region: fraction darker})."""
  out = np.full((n_frames, 5), base)
  t = start_s
  while t * FPS < n_frames:
    c = int(round(t * FPS))
    for off, dips in list(up_dips) + list(down_dips):
      if c + off < n_frames:
        for r, d in dips.items():
          out[c + off, r] = base * (1 - d)
    t += cycle_s
  return out


TOP, BOTTOM, LEFT, MID = 0, 1, 2, 3
# as on the owner's van (Dec 14): up starts at the bottom, back down starts at the top
LO = {"cycle_s": 1.47, "up_dips": [(0, {BOTTOM: .05}), (1, {TOP: .04, LEFT: .04}), (5, {TOP: .08, LEFT: .08})],
      "down_dips": [(12, {TOP: .03}), (13, {TOP: .05, MID: .04}), (16, {BOTTOM: .03})]}
HI = {"cycle_s": 1.0, "up_dips": [(0, {BOTTOM: .03}), (3, {TOP: .02, LEFT: .02})],
      "down_dips": [(8, {TOP: .03, LEFT: .04}), (11, {BOTTOM: .02})]}


def feed_blade(means):
  b = aw.BladeWatch()
  events = []
  for i, m in enumerate(means):
    ev = b.feed(i / FPS, m)
    if ev:
      events.append((round(i / FPS, 2), ev))
  return b, events


def test_mode_is_watch_unless_switched_off(tmp_path):
  path = tmp_path / "auto_wipers"
  assert aw.mode(str(path)) == "watch"
  path.write_text("off\n")
  assert aw.mode(str(path)) == "off"
  path.write_text("nonsense")
  assert aw.mode(str(path)) == "watch"


@pytest.mark.parametrize("speed,per_min", [(LO, 41), (HI, 60)])
def test_one_wipe_per_cycle_up_and_back_counted_once(speed, per_min):
  b, events = feed_blade(blade_means(20 * FPS, **speed))
  wipes = list(b.wipes)                                 # when each started (reported once its way up is over)
  assert len(wipes) == sum(ev == "wipe" for _, ev in events)
  cycles = int((20 - 1 - 1) / speed["cycle_s"]) + 1     # every cycle whose way up is over before the end
  assert cycles <= len(wipes) <= cycles + 1
  assert wipes[0] == pytest.approx(1.0, abs=0.06)
  gaps = np.diff(wipes)
  assert np.all(np.abs(gaps - speed["cycle_s"]) < 0.11)
  assert abs(b.per_minute(wipes[-1] + 0.3) - per_min) < 2


def test_a_single_wipe_is_one_wipe_and_then_the_glass_is_clear():
  means = blade_means(6 * FPS, cycle_s=100, **{k: v for k, v in LO.items() if k != "cycle_s"})
  b, events = feed_blade(means)
  assert [ev for _, ev in events] == ["wipe", "clear"]
  assert b.cleared_at == pytest.approx(1.0 + 16 / FPS + aw.BladeWatch.CLEAR_S, abs=0.06)
  assert b.per_minute(5.0) == 0.0          # one wipe is no rate


def test_slow_changes_and_top_only_dips_are_not_wipes():
  n = 10 * FPS
  means = np.full((n, 5), 50.0)
  means[:, :] += np.linspace(0, 20, n)[:, None]        # a light slowly coming on
  means[60, TOP] *= 0.9                                  # something passing at the top only
  means[120:140, :] = 5.0                                # a car's shadow for a second: not a one-frame dip
  _, events = feed_blade(means)
  assert [ev for _, ev in events if ev == "wipe"] == []


def test_a_dark_picture_shows_no_blade():
  means = np.full((5 * FPS, 5), 2.0)
  means[40, BOTTOM] = 0.5
  _, events = feed_blade(means)
  assert events == []


def texture(seed=0, shape=(300, 480)):
  rng = np.random.default_rng(seed)
  img = rng.integers(40, 200, size=shape).astype(np.float32)
  img[:, :60] = 10                                       # a dark strip: not lit, never counts
  return img


def blur(img, k):
  out = img.copy()
  for _ in range(k):
    out[1:-1, 1:-1] = (out[:-2, 1:-1] + out[2:, 1:-1] + out[1:-1, :-2] + out[1:-1, 2:] + out[1:-1, 1:-1]) / 5
  return out


def test_glass_meter_rises_as_the_picture_blurs_and_ignores_glare():
  g = aw.GlassMeter()
  clean = texture()
  assert g.wet(0.0) is None                             # nothing known before the first wipe
  g.wiped(0.0)
  t = 0.0
  while t <= aw.GlassMeter.CLEAN_S + 0.3:
    g.sample(t, clean)
    t += 0.25
  assert g.clean is not None and g.wet(t) == pytest.approx(0.0, abs=0.01)
  for _ in range(12):
    g.sample(t, blur(clean, 2))
    t += 0.25
  wet = g.wet(t)
  assert wet is not None and wet > 0.3
  glare = blur(clean, 2)
  glare[:150, 200:400] = 255                             # a car's lights on the glass
  for _ in range(12):
    g.sample(t, glare)
    t += 0.25
  assert g.wet(t) is None                                # only glare lately: no answer rather than a wrong one


def test_shadow_picks_speed_from_how_fast_the_glass_fills():
  s = aw.Shadow()
  assert s.level(10.0) == "off"
  for fill, moving, still in ((0.6, "hi", "lo"), (1.5, "lo", "single 2s"), (8.0, "single 8s", "single 8s"),
                              (60.0, "single 20s", "single 20s")):
    s.clear(100.0)
    assert not s.step(100.0 + fill - s.HOLD_S, 0.4)      # over the line: starts counting
    assert s.step(100.0 + fill, 0.4)                     # held a second: now it would wipe
    assert not s.step(100.0 + fill + 0.5, 0.5)           # once per wipe
    assert s.fill == pytest.approx(fill)
    assert s.level(10.0) == moving
    assert s.level(0.0) == still
  s.clear(200.0)
  assert not s.step(200.5, 0.1) and not s.step(203.0, None)


def test_watcher_logs_each_second_and_each_wipe(tmp_path):
  log = aw.Log(str(tmp_path))
  w = aw.Watcher(log)
  means = blade_means(6 * FPS, cycle_s=100, **{k: v for k, v in LO.items() if k != "cycle_s"})
  for i, m in enumerate(means):
    w.frame(i / FPS, _picture(m), texture() if i % aw.GLASS_EVERY == 4 else None, 3.0, 1_800_000_000 + i / FPS)
  files = list(tmp_path.glob("*.jsonl"))
  assert len(files) == 1
  lines = [json.loads(x) for x in files[0].read_text().splitlines()]
  seconds = [x for x in lines if "ev" not in x]
  assert len(seconds) == 5
  assert {"t", "v", "wet", "ls", "br", "clean", "gl", "wp", "wpm", "would", "lvl"} <= set(seconds[0])
  wipes = [x for x in lines if x.get("ev") == "wipe"]
  assert len(wipes) == 1 and wipes[0]["t"] == pytest.approx(1_800_000_001.0, abs=0.06) and wipes[0]["v"] == 3.0
  assert sum(x["wp"] for x in seconds) == 1


def _picture(m):
  """A 12 x 12 picture whose top / bottom halves and left / middle / right thirds have the means asked for (close
  enough: each quarter-block gets the row value scaled by the column's)."""
  top, bottom, left, mid, right = (float(v) for v in m)
  base = (top + bottom) / 2
  rows = np.array([top] * 6 + [bottom] * 6, dtype=np.float64)[:, None]
  cols = np.array([left] * 4 + [mid] * 4 + [right] * 4, dtype=np.float64)[None, :] / base
  return rows * cols


def test_log_keeps_under_its_cap_dropping_old_days(tmp_path):
  for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
    (tmp_path / f"{day}.jsonl").write_text("x" * 1000)
  log = aw.Log(str(tmp_path), cap=2500)
  log.trim()
  assert sorted(p.name for p in tmp_path.glob("*.jsonl")) == ["2026-12-02.jsonl", "2026-12-03.jsonl"]


class FakeProc:
  def __init__(self):
    self.returncode = None
    self.terminated = False

  def poll(self):
    return self.returncode

  def terminate(self):
    self.terminated = True
    self.returncode = -15

  def wait(self, timeout=None):
    return self.returncode

  def kill(self):
    self.returncode = -9


def test_supervisor_runs_the_watcher_only_while_wanted(tmp_path, monkeypatch):
  monkeypatch.setattr(aw, "LOG_DIR", str(tmp_path))
  made = []

  def popen(argv, **kw):
    made.append(argv)
    return FakeProc()

  sup = aw.Supervisor(popen=popen)
  sup.tick(False, 0.0)
  assert made == []
  sup.tick(True, 1.0)
  assert made[-1][-2:] == ["-m", "openpilot.starpilot.system.starview.auto_wipers"] and made[-1][:3] == ["nice", "-n", "10"]
  proc = sup.proc
  sup.tick(True, 2.0)
  assert len(made) == 1                                   # one at a time
  sup.tick(False, 3.0)
  assert proc.terminated and sup.proc is None             # the car turned off
  sup.tick(True, 4.0)
  sup.proc.returncode = 1                                 # it stopped by itself
  sup.tick(True, 5.0)
  assert sup.proc is None
  sup.tick(True, 5.0 + aw.Supervisor.RETRY_S - 1)
  assert sup.proc is None
  sup.tick(True, 5.0 + aw.Supervisor.RETRY_S)
  assert sup.proc is not None and len(made) == 3


def test_starviewd_starts_it_with_the_car_and_not_in_a_replay(tmp_path, monkeypatch):
  from openpilot.starpilot.system.starview import starviewd
  monkeypatch.setattr(aw, "MODE_PATH", str(tmp_path / "auto_wipers"))
  calls = []

  class Sup:
    def __init__(self, log=None):
      pass

    def tick(self, want, now):
      calls.append(want)

    def stop(self):
      calls.append("stop")

  monkeypatch.setattr(aw, "Supervisor", Sup)
  monkeypatch.setattr(aw, "mode", lambda path=aw.MODE_PATH: "watch")
  monkeypatch.setattr(starviewd.time, "sleep", lambda s: None)
  hub = SimpleNamespace(started=True, _replaying=lambda: False)
  starviewd.auto_wipers_thread(hub, rounds=1)
  hub.started = False
  starviewd.auto_wipers_thread(hub, rounds=1)
  hub.started, hub._replaying = True, (lambda: True)
  starviewd.auto_wipers_thread(hub, rounds=1)
  monkeypatch.setattr(aw, "mode", lambda path=aw.MODE_PATH: "off")
  hub._replaying = lambda: False
  starviewd.auto_wipers_thread(hub, rounds=1)
  assert calls == [True, "stop", False, "stop", False, "stop", False, "stop"]


def test_starviewd_main_starts_the_thread():
  src = open(os.path.join(os.path.dirname(aw.__file__), "starviewd.py")).read()
  main = src[src.index("def main():"):]
  assert "target=auto_wipers_thread" in main


def test_the_process_reads_the_road_camera_and_stops_when_switched_off(tmp_path, monkeypatch):
  """run() as on the comma, with a fake camera: a 1/8 and a 1/4 copy of the brightness plane, the speed from carState,
  a line a second in the log, and out when the mode turns off."""
  from openpilot.cereal.visionipc import VisionStreamType
  width, height, stride = 480, 304, 512
  frames = []

  class Client:
    def __init__(self, name, stream, conflate):
      assert (name, stream, conflate) == ("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
      self.stride, self.width, self.height, self.connected = stride, width, height, False

    @staticmethod
    def available_streams(name, block=False):
      return {VisionStreamType.VISION_STREAM_NARROW_ROAD, VisionStreamType.VISION_STREAM_WIDE_ROAD}

    def is_connected(self):
      return self.connected

    def connect(self, block):
      self.connected = True
      return True

    def recv(self, timeout):
      data = np.full(stride * height * 3 // 2, 90, dtype=np.uint8)
      data[:stride * height].reshape(height, stride)[:, width:] = 255     # stride padding: never read
      frames.append(1)
      return SimpleNamespace(data=data)

  class SubMaster:
    def __init__(self, services):
      self.seen = {"carState": True}

    def update(self, timeout):
      pass

    def __getitem__(self, name):
      return SimpleNamespace(vEgo=7.5)

  seen = []
  real_sample = aw.GlassMeter.sample

  def sample(self, t, y):
    seen.append(y.shape)
    return real_sample(self, t, y)

  monkeypatch.setitem(sys.modules, "msgq", SimpleNamespace())
  monkeypatch.setitem(sys.modules, "msgq.visionipc", SimpleNamespace(VisionIpcClient=Client))
  import openpilot.cereal.messaging as messaging
  monkeypatch.setattr(messaging, "SubMaster", SubMaster)
  monkeypatch.setattr(aw, "_configure_process", lambda: None)
  monkeypatch.setattr(aw, "LOG_DIR", str(tmp_path))
  monkeypatch.setattr(aw.GlassMeter, "sample", sample)
  clock = iter(np.arange(0, 100, 0.05))
  monkeypatch.setattr(aw.time, "monotonic", lambda: float(next(clock)))
  modes = iter(["watch"] * 3 + ["off"])
  monkeypatch.setattr(aw, "mode", lambda path=None: next(modes))
  aw.run()
  assert len(frames) > 100
  assert seen and set(seen) == {(height // 4, width // 4)}
  lines = [json.loads(x) for f in tmp_path.glob("*.jsonl") for x in f.read_text().splitlines()]
  assert lines and all(x["v"] == 7.5 for x in lines if "ev" not in x)
