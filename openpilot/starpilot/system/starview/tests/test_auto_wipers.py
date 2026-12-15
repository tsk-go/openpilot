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


@pytest.fixture(autouse=True)
def paths(tmp_path, monkeypatch):
  for name in ("MODE_PATH", "SETTINGS_PATH", "STATUS_PATH", "WIPER_REQUEST", "WIPER_RESULT"):
    monkeypatch.setattr(aw, name, str(tmp_path / name.lower()))
  monkeypatch.setattr(aw, "LOG_DIR", str(tmp_path / "wipers"))
  return tmp_path


def test_mode_from_the_widgets_settings_and_the_old_off_switch(tmp_path):
  assert aw.mode() == "watch"                               # nothing saved yet
  assert aw.save_settings({"mode": "auto"})["mode"] == "auto"
  assert aw.mode() == "auto"
  (tmp_path / "mode_path").write_text("off\n")             # patch 98's switch still stops it
  assert aw.mode() == "off"
  (tmp_path / "mode_path").write_text("nonsense")
  assert aw.mode() == "auto"


def test_settings_are_checked_one_by_one():
  assert aw.load_settings() == aw.DEFAULTS
  out = aw.save_settings({"sens": 8, "rear": 6, "stopSlow": False, "max": "lo", "mode": "bogus", "extra": 1})
  assert out == {**aw.DEFAULTS, "sens": 8, "rear": 6, "stopSlow": False, "max": "lo"}
  assert aw.load_settings() == out
  for bad in ({"sens": 0}, {"sens": 11}, {"sens": True}, {"rear": 3}, {"rear": False}, {"tap": "yes"}, {"max": "mid"}, {}):
    with pytest.raises(ValueError):
      aw.save_settings(bad)
  assert aw.load_settings() == out
  assert aw.threshold({"sens": 1}) > aw.threshold({"sens": 5}) > aw.threshold({"sens": 10})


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
  monkeypatch.setattr(aw.GlassMeter, "sample", sample)
  clock = iter(np.arange(0, 100, 0.05))
  monkeypatch.setattr(aw.time, "monotonic", lambda: float(next(clock)))
  modes = iter(["watch"] * 3 + ["off"])
  monkeypatch.setattr(aw, "mode", lambda path=None: next(modes))
  aw.run()
  assert len(frames) > 100
  assert seen and set(seen) == {(height // 4, width // 4)}
  lines = [json.loads(x) for f in (tmp_path / "wipers").glob("*.jsonl") for x in f.read_text().splitlines()]
  assert lines and all(x["v"] == 7.5 for x in lines if "ev" not in x)
  assert not (tmp_path / "status_path").exists()          # no status left behind for the widget



# ---- auto mode (patch 99) ----

class Drive:
  """The controller on its own: the glass's wetness and the speed, 20 frames a second."""

  def __init__(self, **cfg):
    self.sent = []
    self.c = aw.Controller(self.sent.append)
    self.cfg = {**aw.DEFAULTS, "mode": "auto", **cfg}
    self.t = 0.0

  def run(self, seconds, wet, v=10.0, clears=(), until_cmd=False):
    """Steps for `seconds` (or until the first request with until_cmd); `clears`: times the blade clears the glass,
    seconds after the run starts."""
    out = []
    t0 = self.t
    end = self.t + seconds
    while self.t < end - 1e-9:
      if any(abs(self.t - t0 - c) < 0.026 for c in clears):
        self.c.clear(self.t)
      w = wet(self.t - t0) if callable(wet) else wet
      cmd = self.c.step(self.t, w, v, self.cfg)
      self.t += 0.05
      if cmd:
        out.append((round(self.t - 0.05 - t0, 2), cmd))
        if until_cmd:
          break
    return out


def test_dry_glass_never_wipes_and_the_first_wet_glass_wipes_once():
  d = Drive()
  assert d.run(60, 0.05) == [] and d.run(60, None) == []
  out = d.run(2, 0.5)
  assert [c for _, c in out] == ["wipe front"] and out[0][0] == pytest.approx(0.5, abs=0.06)   # wet for FIRE_S
  assert d.c.state(d.t, 10.0, d.cfg)[:2] == ("single", 2)  # every 12 s from here


def test_the_glass_doesnt_count_until_the_blade_has_cleared_it():
  d = Drive()
  d.run(2, 0.5, until_cmd=True)
  assert d.run(3, 0.5) == []                              # still the wet glass from before the wipe
  out = d.run(2, 0.5)                                     # no clear seen in CLEAR_WAIT_S (a dark street): counts again
  assert [c for _, c in out] == ["wipe front"]


def test_single_wipes_step_down_on_clear_glass_and_up_when_it_fills_early():
  d = Drive()
  d.run(2, 0.5, until_cmd=True)                           # the first wipe; every 12 s from there
  assert d.run(40, 0.02, clears=(1.5,)) == []             # clear at 12 s and again 20 s later: no wipes, back to idle
  assert d.c.level == 0
  d.run(2, 0.5, until_cmd=True)
  out = d.run(8, lambda t: 0.5 if t > 4.0 else 0.0, clears=(1.5,), until_cmd=True)   # wet 2.5 s after it cleared
  assert [c for _, c in out] == ["wipe front"] and d.c.level == 4                     # every 4 s
  out = d.run(4, lambda t: 0.5 if t > 2.5 else 0.0, clears=(1.5,), until_cmd=True)   # wet 1 s after: Lo
  assert [c for _, c in out] == ["wipe front 10"] and d.c.state(d.t, 10.0, d.cfg)[0] == "lo"


def test_lo_and_hi_run_in_blocks_with_a_pause_to_check_the_glass():
  d = Drive()
  d.c.level, d.c.last_wipe, d.c.due_from, d.c.cleared = 4, 0.0, 0.0, 0.5
  out = d.run(1.5, lambda t: 0.5 if t > 0.5 else 0.0, until_cmd=True)   # wet within LO_FILL_S of clearing: Lo
  assert [c for _, c in out] == ["wipe front 10"]
  block = d.c.block_end - d.t
  assert d.run(block + 0.05, 0.6) == []                   # the block runs: nothing else asked
  out = d.run(4, lambda t: 0.5 if t > 2.3 else None, clears=(1.5,), until_cmd=True)
  assert [c for _, c in out] == ["wipe fast 10"]          # wet 0.8 s after the glass cleared: Hi
  assert out[0][0] == pytest.approx(2.8, abs=0.06)
  d.run(d.c.block_end - d.t + 0.05, 0.6)
  out = d.run(5, 0.0, clears=(1.5,), until_cmd=True)      # stays clear through Hi's pause: back to Lo
  assert [c for _, c in out] == ["wipe front 10"]
  d.run(d.c.block_end - d.t + 0.05, 0.6)
  out = d.run(7, 0.0, clears=(1.5,), until_cmd=True)      # and through Lo's: every 4 s
  assert [c for _, c in out] == ["wipe front"] and d.c.level == 4


def test_speed_rules_and_fastest_allowed():
  d = Drive()
  d.c.level = 5
  assert d.c.effective(5, 0.0, d.cfg) == 4                # standing still: one step slower
  assert d.c.effective(4, 25.0, d.cfg) == 5               # above 50 mph: one step faster
  assert d.c.effective(6, 25.0, d.cfg) == 6
  assert d.c.effective(0, 25.0, d.cfg) == 0               # never starts on speed alone
  assert d.c.effective(5, 0.0, {**d.cfg, "stopSlow": False}) == 5
  assert d.c.effective(4, 25.0, {**d.cfg, "hwyFast": False}) == 4
  assert d.c.effective(6, 10.0, {**d.cfg, "max": "lo"}) == 5
  d.c.level, d.c.last_wipe = 1, 0.0                       # every 20 s; at a stop that's idle - no scheduled wipe
  assert d.run(30, 0.2, v=0.0) == []


def test_the_drivers_wipers_win():
  d = Drive()
  d.run(2, 0.5, until_cmd=True)
  ours = d.c.last_wipe
  assert d.c.seen_wipe(ours + 1.0) is False               # our own wipe
  assert d.c.seen_wipe(ours + 10.0) is True               # the stalk or the washer
  assert d.c.state(ours + 10.0, 10.0, d.cfg)[0] == "stalk"
  d.t = ours + 10.0
  assert d.run(25, 0.6) == []                             # hands off
  d.c.seen_wipe(d.t)                                      # still wiping: 30 s from the last one
  assert d.run(29.5, 0.6) == []
  assert d.run(2, 0.6) != []                              # quiet for 30 s: back, from the start


def test_a_busy_card_is_asked_again_and_a_refusal_backs_off():
  d = Drive()
  d.run(2, 0.5, until_cmd=True)
  d.c.answer("wipe front: not sent (busy)", d.t)
  out = d.run(1.5, 0.0)
  assert [c for _, c in out] == ["wipe front"] and out[0][0] == pytest.approx(aw.Controller.RETRY_S, abs=0.06)
  d.c.answer("wipe front: refused by the car (code 22)", d.t)
  assert d.c.state(d.t, 10.0, d.cfg)[0] == "refused"
  assert d.run(59, 0.6) == []


def test_a_rear_wipe_every_few_front_wipes():
  d = Drive(rear=2)
  d.c.level, d.c.last_wipe, d.c.due_from = 3, 0.0, 0.0  # every 7 s, the glass can't be read (wipes on schedule)
  out = d.run(30, None)
  cmds = [c for _, c in out]
  assert cmds[:3] == ["wipe front", "wipe front", "wipe rear"]
  assert out[2][0] - out[1][0] == pytest.approx(2.05, abs=0.06)   # after the front wipe is done
  d = Drive(rear=0)
  d.c.level, d.c.last_wipe, d.c.due_from = 3, 0.0, 0.0
  assert "wipe rear" not in [c for _, c in d.run(30, None)]


def test_watcher_in_auto_mode_asks_card_and_tells_the_widget():
  sent, status = [], []
  w = aw.Watcher(settings=lambda: {**aw.DEFAULTS, "mode": "auto"}, send=sent.append, status=status.append)
  w.control.level, w.control.last_wipe = 2, -100.0       # due at once
  means = np.full(5, 50.0)
  for i in range(3 * FPS):
    w.frame(i / FPS, _picture(means), None, 10.0, 1_800_000_000 + i / FPS)
  assert sent == ["wipe front"]
  assert status and status[-1]["m"] == "auto" and status[-1]["st"] == "single" and status[-1]["iv"] == 12.0
  assert any(e.get("ev") == "cmd" and e["cmd"] == "wipe front" for e in w.events)
  w2 = aw.Watcher(status=status.append)                   # watch: never asks
  for i in range(2 * FPS):
    w2.frame(i / FPS, _picture(means), None, 10.0, 1_800_000_000 + i / FPS)
  assert status[-1]["st"] == "watch" and "would" in status[-1]


def test_card_reads_the_same_files_the_watcher_writes():
  from openpilot.starpilot.system.starview import car_doors
  import importlib
  fresh = importlib.reload(aw)
  try:
    assert (fresh.WIPER_REQUEST, fresh.WIPER_RESULT) == (car_doors.WIPER_REQUEST, car_doors.WIPER_RESULT)
  finally:
    importlib.reload(aw)
