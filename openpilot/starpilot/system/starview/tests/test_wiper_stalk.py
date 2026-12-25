"""The wiper stalk switches Auto (fork patch 128): card writes the stalk's position, auto_wipers.py lays it over the
tablet's mode (the last one touched wins), the controller keeps out on LO / HI and counts the van's own wipes on the
first click. The reading itself: opendbc/car/toyota/tests/test_starview_stalk.py."""
import json
import math
from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.starpilot.system.starview import auto_wipers as aw
from openpilot.starpilot.system.starview import car_doors
from openpilot.starpilot.system.starview.tests.test_auto_wipers import FPS, SINGLE, Drive, _picture, blade_means, filling
from openpilot.starpilot.system.starview.tests.test_car_doors import FakeLocks, make_car, tick


@pytest.fixture(autouse=True)
def paths(tmp_path, monkeypatch):
  for name in ("MODE_PATH", "SETTINGS_PATH", "STATUS_PATH", "WIPER_REQUEST", "WIPER_RESULT", "STATE_PATH", "PICK_PATH"):
    monkeypatch.setattr(aw, name, str(tmp_path / name.lower()))
  stalk = str(tmp_path / "stalk")
  monkeypatch.setattr(aw, "STALK_PATH", stalk)
  monkeypatch.setattr(car_doors, "WIPER_STALK", stalk)
  for name in ("DOOR_REQUEST", "DOOR_RESULT", "WIPER_REQUEST", "WIPER_RESULT", "DRIVER_DOOR", "LOCKS"):
    monkeypatch.setattr(car_doors, name, str(tmp_path / ("card_" + name.lower())))
  return tmp_path


class Stalk:
  """starview_stalk.WiperStalk as card sees it."""

  def __init__(self, position=None, level=None):
    self.enabled, self.listening, self.version, self.replies = True, False, 0, []
    self.position, self.level = position, level

  def to(self, position, level=None):
    self.position, self.level = position, level
    self.version += 1

  def response(self, dat):
    self.replies.append(dat)


@pytest.fixture
def card(monkeypatch):
  """(move the stalk at a time, pick a mode on the tablet at a time): both sides on one clock."""
  now = [100.0]
  monkeypatch.setattr(car_doors.time, "monotonic", lambda: now[0])
  monkeypatch.setattr(aw.time, "monotonic", lambda: now[0])
  locks = FakeLocks()
  locks.stalk = Stalk()
  car = make_car(locks)

  def move(position, t, level=None):
    now[0] = t
    locks.stalk.to(position, level)
    tick(car)

  def pick(mode, t):
    now[0] = t
    aw.save_settings({"mode": mode})
    aw.mode_picked()

  tick(car)
  return NS(move=move, pick=pick, now=now, car=car, locks=locks)


# ---- card ----

def test_card_hands_over_the_sensors_answer_and_writes_the_position(card, paths):
  stalk, car = card.locks.stalk, card.car
  assert json.loads((paths / "stalk").read_text())["pos"] is None       # once at start: the last drive's doesn't count
  can = [(0, [(0x7BB, b"\x10", 0), (0x7BB, b"\x11", 1), (0x758, b"\x12", 0), (0x7BB, b"\x13", 128)])]
  tick(car, can=can)
  assert stalk.replies == []
  stalk.listening = True
  tick(car, can=can)
  assert stalk.replies == [b"\x10"] and card.locks.replies == []        # its own answer, bus 0
  card.move("int", 200.0, 1)
  assert json.loads((paths / "stalk").read_text()) == {"pos": "int", "level": 1, "at": 200.0}
  card.move("int", 210.0, 3)                                            # the ring, not the stalk
  assert json.loads((paths / "stalk").read_text()) == {"pos": "int", "level": 3, "at": 200.0}
  (paths / "stalk").unlink()
  tick(car, 500)
  assert not (paths / "stalk").exists()                                 # only on a change


def test_no_stalk_no_file(paths):
  locks = FakeLocks()
  tick(make_car(locks), 30)
  locks.stalk = Stalk()
  locks.stalk.enabled = False
  tick(make_car(locks), 30)
  assert not (paths / "stalk").exists()


def test_the_paths_are_the_same_on_both_sides():
  source = open(car_doors.__file__).read(), open(aw.__file__).read()
  assert all('"/dev/shm/starview_wiper_stalk"' in s for s in source)


# ---- which mode applies ----

@pytest.mark.parametrize("tablet", ["off", "watch", "auto"])
def test_the_first_click_is_auto_and_off_is_the_tablets_mode(card, tablet):
  aw.save_settings({"mode": tablet})
  assert aw.mode() == tablet                                            # the stalk not known yet
  for t, pos in enumerate(("off", "lo", "hi", None)):
    card.move(pos, 200.0 + t)
    assert aw.mode() == tablet, pos
  card.move("int", 210.0)
  assert aw.mode() == "auto"
  card.move("off", 220.0)
  assert aw.mode() == tablet and aw.load_settings()["mode"] == tablet   # the tablet's own choice is never changed


def test_the_last_one_touched_wins(card):
  card.pick("auto", 150.0)
  card.move("int", 200.0)
  card.pick("off", 210.0)                                               # he taps Off with the stalk still there
  assert aw.mode() == "off"
  card.move("int", 220.0, 2)                                            # the ring
  card.move(None, 230.0)                                                # the sensor missed a few answers ...
  card.move("int", 240.0, 2)                                            # ... and the stalk is where it was
  assert aw.mode() == "off"
  card.move("off", 250.0)
  card.move("int", 260.0, 2)                                            # the stalk again
  assert aw.mode() == "auto"


def test_the_old_off_file_still_stops_it(card, paths):
  card.move("int", 200.0)
  (paths / "mode_path").write_text("off")
  assert aw.mode() == "off"


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"pos": "int"}', '{"pos": "side", "at": 5}', '{"pos": "int", "at": "x"}'])
def test_a_bad_file_is_no_position(paths, text):
  (paths / "stalk").write_text(text)
  assert aw.read_stalk() == (None, 0.0) and aw.mode() == "watch"
  (paths / "pick_path").write_text(text)
  assert aw._picked_at() == -math.inf


def test_the_process_sees_it_within_half_a_second(card):
  settings = aw._Settings()
  assert settings()["mode"] == "watch" and settings()["stalk"] is None
  card.move("int", 200.0)
  assert settings()["mode"] == "auto" and settings()["stalk"] == "int"
  card.move("off", 200.3)
  assert settings()["mode"] == "auto"
  card.now[0] = 200.6
  assert settings()["mode"] == "watch" and settings()["stalk"] == "off"


# ---- what the controller does with it ----

class StalkDrive(Drive):
  def at(self, pos, v=10.0):
    self.cfg["stalk"] = pos
    self.c.stalk_at(pos, self.t, v, self.cfg)

  def run(self, seconds, reading=None, v=10.0, until_cmd=False):
    out, t0, end = [], self.t, self.t + seconds
    while self.t < end - 1e-9:
      self.c.stalk_at(self.cfg.get("stalk"), self.t, v, self.cfg)
      out += [(round(self.t - t0, 2), cmd) for _, cmd in super().run(0.05, (lambda s, a=self.t - t0: reading(a)) if reading else None, v)]
      if out and until_cmd:
        break
    return out


def test_put_on_auto_it_starts_wiping_without_waiting_for_a_stop():
  d = StalkDrive(sens=5)
  d.at("off")
  assert d.run(60) == [] and d.c.rate is None
  d.at("int")
  out = d.run(60)
  assert out[0][0] < 0.1                                                # one right away, as a car's own Auto does
  assert [round(b[0] - a[0]) for a, b in zip(out, out[1:], strict=False) if a[1] == b[1] == "wipe front"][:2] == [20, 20]


def test_a_known_rain_rate_is_kept():
  d = StalkDrive(rate=0.004)
  d.at("off")
  d.at("int")
  assert d.c.rate == 0.004


@pytest.mark.parametrize("pos", ["lo", "hi"])
def test_hands_off_on_the_second_and_third_click(pos):
  d = StalkDrive(rate=0.05, sens=10)
  d.at("int")
  assert d.run(5) != []
  d.at(pos)
  assert d.run(120, filling(0.05), v=0.0) == [] and d.run(120) == []     # the glass wet or not, however long
  assert d.c.state(d.t, 10.0, d.cfg)[0] == "stalk"
  rate = d.c.rate
  d.at("int")
  assert d.run(3) != [] and d.c.rate <= rate                             # back at once, and not at his LO pace


def test_turned_off_from_lo_it_does_not_come_right_back():
  d = StalkDrive(rate=0.004)                                             # Auto on the tablet
  d.at("lo")
  d.run(20)
  d.at("off")
  assert d.run(29.5) == [] and d.run(30) != []


def test_the_vans_own_wipes_count_and_do_not_stop_auto():
  """First click: the van wipes every 6 s by itself. Light rain (a wipe every 9 s would do): the comma adds none. Heavier
  rain (every 4 s): it adds what's missing. Never the 30 s hands-off of a driver's wipe."""
  for rate, some in ((0.07 / 18, False), (0.07 / 8, True)):
    d = StalkDrive(rate=rate, sens=5)
    d.at("int")
    d.c.van_wipe(0.0)
    out = []
    for _ in range(10):
      out += d.run(6.0)
      d.c.van_wipe(d.t)
      assert d.c.state(d.t, 10.0, d.cfg)[0] != "stalk"
    assert bool(out) == some


def test_the_watcher_takes_a_wipe_on_the_first_click_as_the_vans_own():
  def seen(stalk):
    w = aw.Watcher(settings=lambda: {**aw.DEFAULTS, "mode": "auto", "stalk": stalk})
    w.control.rate, w.control.last_wipe = 1e-6, -1000.0
    for i, m in enumerate(blade_means(5 * FPS, cycle_s=100, **SINGLE)):
      w.frame(i / FPS, _picture(m), None, 10.0, i / FPS)
    return w

  w = seen("int")
  assert w.control.backoff_why == "" and w.control.last_wipe == pytest.approx(1.0, abs=0.1)
  assert not [e for e in w.events if e.get("ev") == "stalk"]
  assert [e["sp"] for e in w.events if "ev" not in e] == ["int"] * 4
  assert seen("off").control.backoff_why == "stalk"                      # pushed up once, or the washer: as before
  assert seen(None).control.backoff_why == "stalk"                       # the stalk not known: as before
  w = seen("lo")
  assert w.control.driver == [] and w.control.state(5.0, 10.0, w.settings())[0] == "stalk"


def test_the_widget_shows_auto_when_the_stalk_turned_it_on(card):
  aw.save_settings({"mode": "off"})
  card.move("int", 200.0)
  shown = []
  w = aw.Watcher(settings=aw._Settings(), status=shown.append)
  w.frame(0.0, _picture(np.full(5, 50.0)), None, 10.0, 1.0)
  assert shown[-1]["m"] == "auto"


def test_the_tablets_pick_is_noted(monkeypatch):
  from openpilot.starpilot.system.starview.tests.test_starviewd_control import make_hub
  picked = []
  monkeypatch.setattr(aw, "mode_picked", lambda: picked.append(1))
  hub = make_hub(onroad=True, started=True)
  hub.control({"action": "auto_wipers"})
  hub.control({"action": "auto_wipers", "op": "set", "sens": 7})
  hub.control({"action": "auto_wipers", "op": "set", "mode": "nope", "sens": 7})
  assert picked == []
  assert hub.control({"action": "auto_wipers", "op": "set", "mode": "off"})["settings"]["mode"] == "off" and picked == [1]
