"""Automatic wipers (starview/auto_wipers.py, fork patches 98 - 100): the blade seen by the road camera, new drops on
the glass while the van stands still, the controller that wipes from them, its log, and starviewd running it only
while openpilot is started. Synthetic pictures only (no drive data)."""
import json
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.starpilot.system.starview import auto_wipers as aw

FPS = 20
TOP, BOTTOM, LEFT, MID = 0, 1, 2, 3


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


# as on the owner's van (Dec 14 - 15): the way up starts at the bottom, the way back at the top, 3 - 7 frames each
LO = {"cycle_s": 1.47,
      "up_dips": [(0, {BOTTOM: .08}), (1, {BOTTOM: .05, LEFT: .06}), (2, {TOP: .06, LEFT: .08}), (3, {TOP: .12})],
      "down_dips": [(12, {TOP: .06}), (13, {TOP: .08, MID: .06}), (14, {MID: .06}), (15, {BOTTOM: .05})]}
HI = {"cycle_s": 1.0,
      "up_dips": [(0, {BOTTOM: .06}), (1, {BOTTOM: .04, LEFT: .05}), (2, {TOP: .05})],
      "down_dips": [(8, {TOP: .05, LEFT: .06}), (9, {MID: .05}), (10, {BOTTOM: .04})]}
SINGLE = {k: v for k, v in LO.items() if k != "cycle_s"}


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
  for name in ("MODE_PATH", "SETTINGS_PATH", "STATUS_PATH", "WIPER_REQUEST", "WIPER_RESULT", "STATE_PATH",
               "STALK_PATH", "PICK_PATH"):
    monkeypatch.setattr(aw, name, str(tmp_path / name.lower()))
  monkeypatch.setattr(aw, "LOG_DIR", str(tmp_path / "wipers"))
  return tmp_path


# ---- settings ----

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
  c = aw.Controller(lambda cmd: None)
  assert c.target({"sens": 1}, False) > c.target({"sens": 5}, False) > c.target({"sens": 10}, False)
  assert c.target({"sens": 5}, True) == pytest.approx(c.target({"sens": 5}, False) * aw.Controller.STOP_MORE)
  assert c.target({"sens": 5, "stopSlow": False}, True) == c.target({"sens": 5}, False)


# ---- the blade ----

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


def test_a_single_wipe_is_one_wipe_its_way_back_pairs_with_it_and_then_the_glass_is_clear():
  b, events = feed_blade(blade_means(6 * FPS, cycle_s=100, **SINGLE))
  assert [ev for _, ev in events] == ["wipe", "clear"]
  assert b.cleared_at == pytest.approx(1.0 + 15 / FPS + aw.BladeWatch.CLEAR_S, abs=0.06)
  assert b.paired(b.wipe_t)                              # the way back came 0.6 s later
  assert b.per_minute(5.0) == 0.0                        # one wipe is no rate


def test_beam_shadows_and_moving_lights_are_not_the_blade():
  """Dec 15: under an elevated railway the beams' shadows dimmed the top or bottom 2 - 5 % for a frame or two, every
  0.75 s - taken for the driver's stalk four times. Parked at night a car's lights moving: two frames at 12 %."""
  n = 10 * FPS
  means = np.full((n, 5), 50.0)
  for k in range(1, 12):
    f = int(k * 0.75 * FPS)
    means[f, BOTTOM if k % 2 else TOP] *= 0.96
    means[f + 1, LEFT] *= 0.97
  means[150, BOTTOM] *= 0.88
  means[151, BOTTOM] *= 0.9
  b, events = feed_blade(means)
  assert events == [] and not b.wipes                   # no wipe, no "clear" (no new glass for the meter)


def test_a_night_wipe_with_a_short_way_back_still_pairs():
  up = [(0, {BOTTOM: .05}), (1, {BOTTOM: .04, LEFT: .04}), (2, {TOP: .05})]
  back = [(12, {TOP: .05}), (13, {BOTTOM: .04})]           # two frames: enough to pair, not to be a wipe of its own
  b, events = feed_blade(blade_means(5 * FPS, cycle_s=100, up_dips=up, down_dips=back))
  assert [ev for _, ev in events] == ["wipe", "clear"] and b.paired(b.wipe_t)


def test_slow_changes_and_long_shadows_are_not_wipes():
  n = 10 * FPS
  means = np.full((n, 5), 50.0)
  means[:, :] += np.linspace(0, 20, n)[:, None]        # a light slowly coming on
  means[120:140, :] = 5.0                                # a car's shadow for a second: not a pass
  _, events = feed_blade(means)
  assert [ev for _, ev in events if ev == "wipe"] == []


def test_a_dark_picture_shows_no_blade():
  means = np.full((5 * FPS, 5), 2.0)
  means[40:44, BOTTOM] = 0.5
  _, events = feed_blade(means)
  assert events == []


# ---- the drops ----

class Glass:
  """A still street through the glass: a fixed texture, the camera's noise, and drops that land and stay."""
  H, W = 300, 480

  def __init__(self, seed=0):
    self.rng = np.random.default_rng(seed)
    base = self.rng.integers(30, 220, size=(self.H // 6, self.W // 6)).astype(np.float32)
    self.base = np.kron(base, np.ones((6, 6), np.float32))     # blocks: detail at the drops' scale
    self.drops = np.zeros((self.H, self.W), np.float32)
    yy, xx = np.mgrid[-6:7, -6:7]
    self.blob = np.clip(1.0 - np.hypot(yy, xx) / 5.0, 0, 1) * 40.0

  def rain(self, n):
    for _ in range(n):
      y, x = self.rng.integers(10, self.H - 10), self.rng.integers(10, self.W - 10)
      self.drops[y - 6:y + 7, x - 6:x + 7] += self.blob

  def wipe(self):
    self.drops[:] = 0

  def picture(self):
    return np.clip(self.base + self.drops + self.rng.normal(0, 1.5, self.base.shape), 0, 255).astype(np.uint8)


def run_meter(m, glass, seconds, t0, v=0.0, every=None, rain_per_s=0.0, out=None):
  """Samples at the camera's glass rate (20 / GLASS_EVERY a second); rain_per_s drops a second land meanwhile."""
  dt = aw.GLASS_EVERY / FPS
  t = t0
  owed = 0.0
  while t < t0 + seconds - 1e-9:
    owed += rain_per_s * dt
    if owed >= 1:
      glass.rain(int(owed))
      owed -= int(owed)
    if every:
      every(t)
    m.speed(t, v)
    m.sample(t, glass.picture(), False)
    if out is not None and m.reading is not None:
      out.append((t, *m.reading))
    t += dt
  return t


def test_dry_glass_reads_nothing_and_new_drops_count_up():
  m, g = aw.DropMeter(), Glass()
  readings = []
  t = run_meter(m, g, 30.0, 0.0, out=readings)
  assert m.ref_kind == "stop" and readings
  first = readings[0]
  assert first[2] == pytest.approx(0.0, abs=0.5)        # the zero: right after the meter's own noise is known
  assert max(r[1] for r in readings) < aw.Controller.NOISE   # 30 s of still, dry glass
  start = len(readings)
  run_meter(m, g, 20.0, t, rain_per_s=4.0, out=readings)
  ws = [r[1] for r in readings[start:]]
  assert ws[-1] > 0.05 and ws[-1] > ws[len(ws) // 2] > ws[0]    # grows as drops land


def test_moving_there_is_no_reading_and_a_new_stop_starts_over():
  m, g = aw.DropMeter(), Glass()
  t = run_meter(m, g, 8.0, 0.0)
  assert m.reading is not None
  t = run_meter(m, g, 2.0, t, v=5.0)
  assert m.reading is None and m.ref is None
  t = run_meter(m, g, 1.5, t)
  assert m.reading is None                               # settling, then a second for the reference
  t = run_meter(m, g, 4.0, t)
  assert m.reading is not None and m.reading[1] < 2.0


def test_a_moving_picture_gets_no_reference():
  m, g = aw.DropMeter(), Glass()
  shift = [0]

  def creep(t):
    shift[0] += 3
    g.base = np.roll(g.base, 3, axis=1)                  # the van still creeping though its speed reads 0
  run_meter(m, g, 6.0, 0.0, every=creep)
  assert m.ref is None and m.reading is None


def test_a_car_that_leaves_or_a_lone_jump_hardly_counts():
  m, g = aw.DropMeter(), Glass()
  readings = []
  t = run_meter(m, g, 8.0, 0.0, out=readings)
  g.base[60:200, 100:260] = Glass(seed=5).base[60:200, 100:260]   # a car pulls away: a big patch of new picture
  t = run_meter(m, g, 6.0, t, out=readings)
  assert readings[-1][1] < 0.02
  g.rain(40)                                             # forty drops in one go and then nothing: a step, not rain
  run_meter(m, g, 10.0, t, out=readings)
  assert readings[-1][1] < 0.03


def test_the_van_creeping_adds_nothing_and_the_count_goes_on():
  """Patch 104 (Dec 15 11:20 drive): the van inches forward with its speed still reading 0 - the whole picture shifts
  and W jumped 0.03 - 0.07 at once. The meter takes a new reference and counts on from the water it had."""
  m, g = aw.DropMeter(), Glass()
  readings = []
  t = run_meter(m, g, 10.0, 0.0, rain_per_s=3.0, out=readings)
  before = readings[-1]
  assert before[1] > 0.01 and before[3] == "stop" and m.corr > 0.9
  g.base = np.roll(np.roll(g.base, 1, axis=0), 1, axis=1)     # the van inches up: the street a pixel over, the drops
                                                               # on the glass where they were
  after = []
  t = run_meter(m, g, 6.0, t, out=after)
  assert m.moves == 1
  assert after and max(r[1] for r in after) < before[1] + 0.01   # no jump
  assert after[-1][2] > before[2] and after[-1][3] == "stop"     # the same stretch: its age goes on
  t = run_meter(m, g, 10.0, t, rain_per_s=3.0, out=after)
  assert after[-1][1] > before[1] + 0.01                         # and new drops add to what it had
  m.blade("wipe")
  assert m.carry == 0.0 and m.carry_from is None


def test_rain_landing_is_not_taken_for_the_van_moving():
  m, g = aw.DropMeter(), Glass()
  run_meter(m, g, 30.0, 0.0, rain_per_s=8.0)                    # heavy rain at a stop
  assert m.moves == 0 and m.reading[0] > 0.05


def test_after_a_wipe_the_meter_starts_from_the_clean_glass():
  m, g = aw.DropMeter(), Glass()
  t = run_meter(m, g, 12.0, 0.0, rain_per_s=4.0)
  assert m.reading[0] > 0.02
  m.blade("wipe")
  assert m.reading is None
  g.wipe()
  m.blade("clear")
  assert m.pending == "wipe"
  readings = []
  run_meter(m, g, 5.0, t, out=readings)
  assert readings and readings[0][3] == "wipe" and readings[-1][1] < 0.01


def test_filtered_counts_steady_growth_and_caps_a_lone_jump():
  steady = list(np.arange(1, 21) * 0.004)
  assert aw.DropMeter.filtered(steady) == pytest.approx(0.08, abs=0.005)
  jump = [0.001] * 4 + [0.06] * 16
  assert aw.DropMeter.filtered(jump) < 0.01
  noisy = list(0.02 + np.random.default_rng(1).normal(0, 0.004, 30))
  assert aw.DropMeter.filtered(noisy) < 0.03


# ---- the controller ----

class Drive:
  """The controller on its own: DropMeter's reading and the speed, 20 frames a second."""

  def __init__(self, rate=None, **cfg):
    self.sent = []
    self.c = aw.Controller(self.sent.append, rate)
    self.cfg = {**aw.DEFAULTS, "mode": "auto", **cfg}
    self.t = 0.0

  def run(self, seconds, reading=None, v=10.0, until_cmd=False):
    """`reading`: a function of the seconds since the run started giving (W, age, kind) or None."""
    out = []
    t0 = self.t
    end = self.t + seconds
    while self.t < end - 1e-9:
      r = reading(self.t - t0) if callable(reading) else reading
      cmd = self.c.step(self.t, r, v, self.cfg)
      self.t += 0.05
      if cmd:
        out.append((round(self.t - 0.05 - t0, 2), cmd))
        if until_cmd:
          break
    return out


def filling(rate, start=0.0, kind="stop"):
  """A meter reading the glass filling at `rate` W a second from `start` seconds into the run."""
  return lambda s: (max(0.0, (s - start) * rate), s - start, kind) if s >= start + 0.5 else None


def test_idle_stays_idle_on_dry_glass_and_driving():
  d = Drive()
  assert d.run(120, filling(0.0001), v=0.0) == []        # a long red light, the glass dry
  assert d.run(60, None, v=20.0) == []                    # driving: nothing to go by
  assert d.c.rate is None and d.c.state(d.t, 20.0, d.cfg)[0] == "idle"


def test_glass_filling_at_a_stop_wipes_at_the_wipe_point_and_sets_the_rate():
  d = Drive(sens=5)
  target = d.c.target(d.cfg, True)
  out = d.run(30, filling(0.01), v=0.0, until_cmd=True)
  assert [c for _, c in out] == ["wipe front"]
  assert out[0][0] == pytest.approx(target / 0.01, abs=0.1)
  assert d.c.rate == pytest.approx((target - aw.Controller.NOISE) / (target / 0.01), rel=0.02)


def test_one_timing_raises_the_rate_at_most_twice():
  """Patch 104: one misread stop set the rate 2.4 x too high (Hi for three minutes in light rain)."""
  d = Drive(rate=0.005, sens=10)
  d.c.rate_t = 0.0
  out = d.run(5, filling(0.05), v=0.0, until_cmd=True)        # ten times the rate it had
  assert [c for _, c in out] == ["wipe front"]
  assert d.c.rate == pytest.approx(0.01, rel=0.01)
  d.c.last_wipe = None
  d.run(5, filling(0.05, start=0.0), v=0.0, until_cmd=True)  # the next stop says the same: it keeps climbing
  assert d.c.rate == pytest.approx(0.02, rel=0.02)
  d = Drive(rate=0.006, sens=10)
  d.run(30, filling(0.002), v=0.0, until_cmd=True)            # lighter rain: down at once, half the way
  assert d.c.rate == pytest.approx(0.5 * (0.006 + (d.c.target(d.cfg, True) - aw.Controller.NOISE) /
                                          (d.c.target(d.cfg, True) / 0.002)), rel=0.03)


def test_too_slow_from_idle_is_drift_not_rain():
  d = Drive(sens=10)
  slow = (d.c.target(d.cfg, True) + 0.001) / (aw.Controller.START_AGE_S + 10)   # gets there only after START_AGE_S
  assert d.run(aw.Controller.START_AGE_S + 15, filling(slow), v=0.0) == []


def test_driving_wipes_on_the_stops_timing_faster_the_faster_it_goes():
  d = Drive(rate=0.004, sens=5)
  target = d.c.target(d.cfg, False)
  for v in (5.0, 25.0):
    d.c.last_wipe = d.t
    out = d.run(60, None, v=v, until_cmd=True)
    expected = target / (0.004 * (1 + v / aw.Controller.RAIN_MPS))
    assert [c for _, c in out] == ["wipe front"] and out[0][0] == pytest.approx(expected, rel=0.03)   # (fading)
  assert d.c.state(d.t, 5.0, d.cfg)[:2] == ("single", 2)
  assert d.c.state(d.t, 25.0, d.cfg)[:2] == ("single", 4)
  assert d.c.state(d.t, 25.0, {**d.cfg, "hwyFast": False})[1] == 1


def test_heavy_rain_runs_lo_and_hi_in_holds_and_fastest_allowed():
  d = Drive(rate=0.02, sens=5)
  out = d.run(1, None, v=10.0)
  assert [c for _, c in out] == ["wipe front 10"]         # 0.07 / (0.02 x 2) = 1.75 s: Lo
  d = Drive(rate=0.05, sens=5, rear=0)
  assert [c for _, c in d.run(1, None, v=15.0)] == ["wipe fast 10"]
  block = d.c.block_end - d.t
  assert d.run(block - 0.1, None, v=15.0) == []           # the hold runs: nothing else asked
  assert [c for _, c in d.run(0.5, None, v=15.0)] == ["wipe fast 10"]   # driving, the holds follow each other
  d = Drive(rate=0.05, sens=5, max="lo")
  assert [c for _, c in d.run(1, None, v=15.0)] == ["wipe front 10"]


def test_standing_still_after_a_hold_the_glass_gets_to_show_its_rate():
  d = Drive(rate=0.05, sens=5)
  d.run(1, None, v=15.0, until_cmd=True)
  d.run(d.c.block_end - d.t + 0.05, None, v=0.0)          # the hold ends at a stop: a pause
  target = d.c.target(d.cfg, True)
  out = d.run(aw.Controller.PAUSE_S + 1, filling(0.03, start=1.0, kind="wipe"), v=0.0, until_cmd=True)
  assert out and out[0][0] == pytest.approx(1.0 + target / 0.03, abs=0.1)   # wiped at the wipe point
  assert d.c.rate < 0.05                                   # the lighter rain it timed


def test_standing_still_scheduled_wipes_wait_for_the_meter():
  d = Drive(rate=0.02, sens=5)                            # standing: every 0.105 / 0.02 = 5.25 s
  d.c.last_wipe = 0.0
  out = d.run(10, None, v=0.0, until_cmd=True)            # no reading at all (a dark street): after METER_S
  assert out and out[0][0] == pytest.approx(aw.Controller.METER_S, abs=0.06)
  d.c.last_wipe = d.t
  assert d.run(20, filling(0.001, start=1.5), v=0.0) == []   # a reading that stays under the wipe point: no wipe


def test_a_reading_from_before_our_wipe_is_not_counted_again():
  d = Drive(rate=0.004, sens=5)
  wet = (0.2, 30.0, "stop")
  out = d.run(0.1, wet, v=0.0)
  assert [c for _, c in out] == ["wipe front"]
  assert d.run(3, lambda s: (0.2, 30.0 + s, "stop"), v=0.0) == []   # the same reference: from before the wipe


def test_the_rate_fades_while_driving_and_goes_idle():
  d = Drive(rate=0.004, sens=5)
  d.c.rate_t = 0.0
  d.run(1, None, v=10.0)
  d.t += 3 * aw.Controller.FADE_S
  d.c.last_wipe = d.t
  assert d.c.plan(d.t, 10.0, d.cfg)[1] > 3 * d.c.target(d.cfg, False) / (0.004 * 2)
  d.t += 10 * aw.Controller.FADE_S
  assert d.c.plan(d.t, 10.0, d.cfg)[0] == 0               # over MAX_S: no rain


def test_driving_off_a_long_dry_stop_lowers_the_rate():
  d = Drive(rate=0.004, sens=5)
  d.c.last_wipe = -100.0
  d.run(20, filling(0.0002), v=0.0)
  d.run(0.1, None, v=5.0)
  assert d.c.rate < 0.003


def test_the_drivers_wipers_win_and_teach_their_pace():
  d = Drive(sens=5)
  assert d.c.seen_wipe(5.0) is True                      # idle, then the stalk
  assert d.c.state(5.0, 10.0, d.cfg)[0] == "stalk"
  for k in range(1, 6):
    assert d.c.seen_wipe(5.0 + 3 * k) is True            # every 3 s for 15 s: more than a washer run
  d.t = 20.0
  assert d.run(29.5, None) == []                          # hands off until 30 s after the last one
  d.run(1.0, None)
  lv, iv = d.c.plan(d.t, 10.0, d.cfg)
  assert iv == pytest.approx(3.0, rel=0.05)               # the driver's pace


def test_a_washer_run_teaches_nothing():
  d = Drive(sens=5)
  for k in range(4):
    d.c.seen_wipe(10.0 + 1.5 * k)
  d.t = 15.0
  d.run(40, None)
  assert d.c.rate is None


def test_our_own_wipes_are_not_the_stalk():
  d = Drive(rate=0.004, sens=5)
  out = d.run(30, None, until_cmd=True)
  t = d.c.last_wipe
  assert out and d.c.seen_wipe(t + 0.6) is False and d.c.ours(t + 2.9)
  assert d.c.seen_wipe(t - 0.5) is True                   # started before we asked: not ours


def test_a_busy_card_is_asked_again_and_a_refusal_backs_off():
  d = Drive(rate=0.004)
  d.run(30, None, until_cmd=True)
  d.c.answer("wipe front: not sent (busy)", d.t)
  out = d.run(1.5, None)
  assert [c for _, c in out] == ["wipe front"] and out[0][0] == pytest.approx(aw.Controller.RETRY_S, abs=0.06)
  d.c.answer("wipe front: refused by the car (code 22)", d.t)
  assert d.c.state(d.t, 10.0, d.cfg)[0] == "refused"
  assert d.run(59, None) == []


def test_a_rear_wipe_every_few_front_wipes():
  d = Drive(rate=0.01, rear=2, sens=5)                    # 0.07 / (0.01 x 2) = 3.5 s apart at 10 m/s
  cmds = [c for _, c in d.run(20, None)]
  assert cmds[:3] == ["wipe front", "wipe front", "wipe rear"]
  d = Drive(rate=0.01, rear=0, sens=5)
  assert "wipe rear" not in [c for _, c in d.run(20, None)]


# ---- the watcher ----

def _picture(m):
  """A 12 x 12 picture whose top / bottom halves and left / middle / right thirds have the means asked for (close
  enough: each quarter-block gets the row value scaled by the column's)."""
  top, bottom, left, mid, right = (float(v) for v in m)
  base = (top + bottom) / 2
  rows = np.array([top] * 6 + [bottom] * 6, dtype=np.float64)[:, None]
  cols = np.array([left] * 4 + [mid] * 4 + [right] * 4, dtype=np.float64)[None, :] / base
  return rows * cols


def test_watcher_logs_each_second_and_each_wipe(tmp_path):
  log = aw.Log(str(tmp_path))
  w = aw.Watcher(log)
  means = blade_means(6 * FPS, cycle_s=100, **SINGLE)
  g = Glass()
  for i, m in enumerate(means):
    w.frame(i / FPS, _picture(m), g.picture() if i % aw.GLASS_EVERY == 2 else None, 3.0, 1_800_000_000 + i / FPS)
  files = list(tmp_path.glob("*.jsonl"))
  assert len(files) == 1
  lines = [json.loads(x) for x in files[0].read_text().splitlines()]
  seconds = [x for x in lines if "ev" not in x]
  assert len(seconds) == 5
  assert {"t", "v", "w", "age", "ref", "steady", "rate", "iv", "wp", "wpm", "m", "st", "lv"} <= set(seconds[0])
  wipes = [x for x in lines if x.get("ev") == "wipe"]
  assert len(wipes) == 1 and wipes[0]["t"] == pytest.approx(1_800_000_001.0, abs=0.06) and wipes[0]["v"] == 3.0
  assert sum(x["wp"] for x in seconds) == 1
  assert [x for x in lines if x.get("ev") == "stalk"] == [{"ev": "stalk", "t": wipes[0]["t"], "v": 3.0}]


def test_watcher_in_auto_mode_asks_card_and_tells_the_widget():
  sent, status = [], []
  w = aw.Watcher(settings=lambda: {**aw.DEFAULTS, "mode": "auto", "sens": 5}, send=sent.append, status=status.append)
  w.control.rate, w.control.last_wipe = 0.004, 0.0
  means = np.full(5, 50.0)
  for i in range(10 * FPS):
    w.frame(i / FPS, _picture(means), None, 10.0, 1_800_000_000 + i / FPS)
  assert sent == ["wipe front"]                           # 0.07 / (0.004 x 2) = 8.75 s
  assert status[-1]["m"] == "auto" and status[-1]["st"] == "single" and status[-1]["iv"] == pytest.approx(8.8, abs=0.1)
  assert status[-1]["wet"] is None and status[-1]["thr"] == aw.WET_MARK     # driving: no reading
  assert any(e.get("ev") == "cmd" and e["cmd"] == "wipe front" for e in w.events)
  sent2 = []
  w2 = aw.Watcher(send=sent2.append, status=status.append)   # watch: the same decisions, never asks
  w2.control.rate, w2.control.last_wipe = 0.004, 0.0
  for i in range(10 * FPS):
    w2.frame(i / FPS, _picture(means), None, 10.0, 1_800_000_000 + i / FPS)
  assert sent2 == [] and status[-1]["st"] == "watch" and status[-1]["would"] == "single 9s"
  assert any(e.get("ev") == "would" for e in w2.events)


def test_the_widgets_wetness_bar_puts_the_wipe_point_at_its_mark():
  w = aw.Watcher(settings=lambda: {**aw.DEFAULTS, "sens": 5})
  target = w.control.target(w.settings(), True)
  st = w.widget_status(0.0, (target / 2, 5.0, "stop"), 0.0, w.settings(), 1.0)
  assert st["wet"] == pytest.approx(aw.WET_MARK / 2, abs=0.01) and st["thr"] == aw.WET_MARK


def test_the_drivers_wipe_is_seen_only_with_its_way_back():
  w = aw.Watcher(settings=lambda: {**aw.DEFAULTS, "mode": "auto"})
  up_only = blade_means(5 * FPS, cycle_s=100, up_dips=SINGLE["up_dips"], down_dips=[])
  for i, m in enumerate(up_only):
    w.frame(i / FPS, _picture(m), None, 10.0, i / FPS)
  assert w.control.backoff_why == "" and not [e for e in w.events if e.get("ev") == "stalk"]
  w = aw.Watcher(settings=lambda: {**aw.DEFAULTS, "mode": "auto"})
  for i, m in enumerate(blade_means(5 * FPS, cycle_s=100, **SINGLE)):
    w.frame(i / FPS, _picture(m), None, 10.0, i / FPS)
  assert w.control.backoff_why == "stalk" and w.control.state(5.0, 10.0, w.settings())[0] == "stalk"


def test_the_rain_rate_carries_to_the_next_drive_for_a_while(tmp_path):
  path = str(tmp_path / "state.json")
  w = aw.Watcher(state_path=path, wall=1000.0)
  assert w.control.rate is None
  w.control.rate = 0.004
  w._save_rate(10.0, 1000.0)
  assert json.load(open(path)) == {"t": 1000.0, "rate": 0.004}
  w2 = aw.Watcher(state_path=path, wall=1000.0 + 300)
  assert w2.control.rate == pytest.approx(0.004 * 0.5 ** (300 / aw.Controller.FADE_S))
  assert aw.Watcher(state_path=path, wall=1000.0 + aw.Watcher.STATE_S + 1).control.rate is None
  assert aw.Watcher(state_path=path, wall=900.0).control.rate is None      # a clock that went back
  open(path, "w").write("nonsense")
  assert aw.Watcher(state_path=path, wall=1000.0).control.rate is None


def test_log_keeps_under_its_cap_dropping_old_days(tmp_path):
  for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
    (tmp_path / f"{day}.jsonl").write_text("x" * 1000)
  log = aw.Log(str(tmp_path), cap=2500)
  log.trim()
  assert sorted(p.name for p in tmp_path.glob("*.jsonl")) == ["2026-12-02.jsonl", "2026-12-03.jsonl"]


# ---- the process ----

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
  a line a second in the log, the rain rate kept for the next drive, and out when the mode turns off."""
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
  real_sample = aw.DropMeter.sample

  def sample(self, t, y, blade_open):
    seen.append(y.shape)
    return real_sample(self, t, y, blade_open)

  monkeypatch.setitem(sys.modules, "msgq", SimpleNamespace())
  monkeypatch.setitem(sys.modules, "msgq.visionipc", SimpleNamespace(VisionIpcClient=Client))
  import openpilot.cereal.messaging as messaging
  monkeypatch.setattr(messaging, "SubMaster", SubMaster)
  monkeypatch.setattr(aw, "_configure_process", lambda: None)
  monkeypatch.setattr(aw.DropMeter, "sample", sample)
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


def test_card_reads_the_same_files_the_watcher_writes():
  from openpilot.starpilot.system.starview import car_doors
  import importlib
  fresh = importlib.reload(aw)
  try:
    assert (fresh.WIPER_REQUEST, fresh.WIPER_RESULT) == (car_doors.WIPER_REQUEST, car_doors.WIPER_RESULT)
  finally:
    importlib.reload(aw)
