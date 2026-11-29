"""Patch 84: the USB hub's pull on the comma's battery reading while the car is off (hub_drop.py, hub_power.py).
The owner's numbers, parked (Nov 29): hub off 12.55 V at 0.17 A, hub on 11.78 V at 1.14 A."""
import json
import os
import re

from openpilot.common.basedir import BASEDIR
from openpilot.starpilot.system.starview import hub_drop
from openpilot.starpilot.system.starview.hub_power import HubPower

ON = (11780, 1140)      # hub on: the reading and the comma's current
OFF = (12550, 170)      # hub off
OHM = (OFF[0] - ON[0]) / (ON[1] - OFF[1])


def make(tmp_path, learned=None, delay_min=5, state=True):
  vbus = tmp_path / "enable"
  vbus.write_text("1\n")
  cfg = tmp_path / "hub_power.json"
  cfg.write_text(json.dumps({"on": True, "delay_min": delay_min}))
  if learned is not None:
    (tmp_path / "hub_drop.json").write_text(json.dumps(learned))
  logs = []
  hp = HubPower(vbus=str(vbus), cfg=str(cfg), log=logs.append, wall=lambda: 1000.0,
                drop_state=str(tmp_path / "state.json") if state else None)
  return hp, vbus, logs


def port(vbus):
  return vbus.read_text().strip()


def park(hp, vbus, reading, until, t=0.0, step=0.5):
  """Drive, then stand with the car off; the reading follows the port (ON while it's on, OFF once it's off)."""
  hp.tick(t, True, True, volts_mv=14200, amps_ma=600)
  return stand(hp, vbus, reading, until, t + step, step)


def stand(hp, vbus, reading, until, t, step=0.5):
  while t < until:
    mv, ma = reading if port(vbus) == "1" else OFF
    hp.tick(t, False, False, volts_mv=mv, amps_ma=ma)
    t += step
  return t


def test_the_first_park_cuts_it_after_a_minute_and_learns_the_wiring(tmp_path):
  hp, vbus, logs = make(tmp_path)
  assert hp.drop.ohm is None
  park(hp, vbus, ON, 100)
  assert port(vbus) == "0" and "battery low" in hp.events[-1]["why"]     # as before: nothing learned yet
  assert abs(hp.drop.ohm - OHM) < 0.01 and abs(hp.drop.base_ma - OFF[1]) < 1
  saved = json.loads((tmp_path / "hub_drop.json").read_text())
  assert abs(saved["ohm"] - OHM) < 0.01 and saved["n"] == 1
  assert any("0.79 ohm" in ln for ln in logs)


def test_with_the_wiring_known_the_five_minutes_hold(tmp_path):
  hp, vbus, _ = make(tmp_path, learned={"ohm": OHM, "base_ma": 170})
  park(hp, vbus, ON, 299)
  assert port(vbus) == "1" and not hp.cut
  st = hp.status(299)
  assert abs(st["battery_v"] - 12.55) < 0.02 and abs(st["battery_read_v"] - 11.78) < 0.02
  assert abs(st["hub_drop_v"] - 0.77) < 0.02 and st["wiring_ohm"] == round(OHM, 2)
  stand(hp, vbus, ON, 320, t=299.5)
  assert port(vbus) == "0"
  assert hp.events[-1]["why"].startswith("car off")


def test_a_battery_really_low_still_turns_it_off(tmp_path):
  hp, vbus, _ = make(tmp_path, learned={"ohm": OHM, "base_ma": 170})
  park(hp, vbus, (11100, 1140), 200)         # 11.87 V without the hub: under 12.0
  assert port(vbus) == "0" and "battery low (11.9 V)" in hp.events[-1]["why"]


def test_the_lift_is_capped_and_follows_the_current(tmp_path):
  assert hub_drop.lift(1140, OHM, 170) == OHM * 970
  assert hub_drop.lift(400, OHM, 170) == OHM * 230               # the tablet charged: less current, less lift
  assert hub_drop.lift(100, OHM, 170) == 0.0
  assert hub_drop.lift(5000, 1.5, 170) == hub_drop.MAX_LIFT_MV
  assert hub_drop.lift(5000, 9.0, 170) == hub_drop.MAX_LIFT_MV
  for bad in [(None, OHM, 170), (1140, None, 170), (1140, OHM, None), (1140, 0, 170), (1140, -1, 170), ("x", OHM, 170)]:
    assert hub_drop.lift(*bad) == 0.0


def test_published_only_while_the_hub_runs_on_the_port(tmp_path):
  hp, vbus, _ = make(tmp_path, learned={"ohm": OHM, "base_ma": 170})
  state = tmp_path / "state.json"
  hp.tick(0, True, True, volts_mv=14200, amps_ma=600)
  assert not state.exists()                                        # car on: the hub has its own supply
  hp.tick(1, False, False, volts_mv=ON[0], amps_ma=ON[1])
  d = json.loads(state.read_text())
  assert abs(d["ohm"] - OHM) < 1e-6 and d["base_ma"] == 170 and d["mono"] == 1
  stand(hp, vbus, ON, 320, t=1.5)
  assert port(vbus) == "0" and not state.exists()                 # hub off: the reading is the battery again
  hp.tick(400, True, True, volts_mv=14200, amps_ma=600)
  assert port(vbus) == "1" and not state.exists()


def test_nothing_published_before_it_is_learned(tmp_path):
  hp, vbus, _ = make(tmp_path)
  park(hp, vbus, ON, 30)
  assert not (tmp_path / "state.json").exists()


def test_tests_and_other_users_never_write_the_ram_file(tmp_path):
  hp, vbus, _ = make(tmp_path, learned={"ohm": OHM, "base_ma": 170}, state=False)
  park(hp, vbus, ON, 30)
  assert hp.drop_state is None


def test_a_comma_without_a_current_reading_learns_nothing(tmp_path):
  """comma 3 / 3X: the panda doesn't measure its current (0 mA) - the hub goes off on the low reading as before."""
  hp, vbus, _ = make(tmp_path)
  hp.tick(0, True, True, volts_mv=14200, amps_ma=0)
  t = 0.5
  while t < 100:
    hp.tick(t, False, False, volts_mv=ON[0] if port(vbus) == "1" else OFF[0], amps_ma=0)
    t += 0.5
  assert port(vbus) == "0" and hp.drop.ohm is None


def test_the_car_starting_right_after_a_switch_off_teaches_nothing(tmp_path):
  hp, vbus, _ = make(tmp_path)
  hp.tick(0, True, True, volts_mv=14200, amps_ma=600)
  t = 0.5
  while port(vbus) == "1":
    hp.tick(t, False, False, volts_mv=ON[0], amps_ma=ON[1])
    t += 0.5
  assert hp.drop.pending is not None
  hp.tick(t, False, False, volts_mv=OFF[0], amps_ma=OFF[1])
  for k in range(1, 30):                                           # car on 1 s after: the hub back on
    hp.tick(t + 0.5 + k * 0.5, True, True, volts_mv=14200, amps_ma=600)
  assert port(vbus) == "1" and hp.drop.ohm is None and hp.drop.pending is None


def test_a_reading_that_goes_the_wrong_way_teaches_nothing():
  lr = hub_drop.Learner(path="/nonexistent/dir/hub_drop.json")
  for i in range(10):
    lr.sample(i * 0.5, 12500, 1140)
  lr.switched_off(5.0)
  for i in range(11, 30):
    assert lr.sample(i * 0.5, 12400, 170) is None                 # lower with the hub off: not wiring
  assert lr.ohm is None and lr.pending is None


def test_learning_again_moves_halfway(tmp_path):
  lr = hub_drop.Learner(path=str(tmp_path / "d.json"))
  lr.ohm, lr.base_ma, lr.n = 0.5, 150.0, 1
  for i in range(10):
    lr.sample(i * 0.5, ON[0], ON[1])
  lr.switched_off(5.0)
  got = None
  for i in range(11, 30):
    got = lr.sample(i * 0.5, OFF[0], OFF[1]) or got
  assert got is not None and abs(lr.ohm - (0.5 + OHM) / 2) < 1e-6 and lr.n == 2


def test_reader(tmp_path):
  path = tmp_path / "state.json"
  now = [100.0]
  rd = hub_drop.Reader(str(path), clock=lambda: now[0])
  assert rd.resting(11780, 1140) == 11780                          # nothing published
  assert rd.resting(None, 1140) is None
  hub_drop.publish(str(path), OHM, 170, 100.0)
  now[0] = 101.0
  assert rd.resting(11780, 1140) == 11780                          # read again only every 2 s
  now[0] = 102.5
  assert rd.resting(11780, 1140) == 12550
  assert rd.resting(11780, 170) == 11780                           # the comma's own current: nothing added
  now[0] = 100.0 + hub_drop.STALE_S + 3
  assert rd.resting(11780, 1140) == 11780                          # starviewd stopped publishing: as read
  path.write_text("not json")
  now[0] += 3
  assert rd.resting(11780, 1140) == 11780
  hub_drop.unpublish(str(path))
  hub_drop.unpublish(str(path))                                    # twice is fine
  now[0] += 3
  assert rd.resting(11780, 1140) == 11780


def test_paths():
  assert hub_drop.STATE == "/dev/shm/starview_hub_drop.json"
  assert hub_drop.LEARNED == "/data/starview/hub_drop.json"
  hp = HubPower(vbus="/nonexistent", cfg="/data/starview/hub_power.json")
  assert hp.drop.path == hub_drop.LEARNED and hp.drop_state is None


def test_hardwared_hook_in_place():
  """hardwared hands the comma's own low-voltage shutdown the reading without the hub (one import, one line)."""
  src = open(os.path.join(BASEDIR, "openpilot/system/hardware/hardwared.py")).read()
  assert "from openpilot.starpilot.system.starview import hub_drop  # fork" in src
  pattern = (r"\n    voltage = None if peripheralState\.pandaType == .*?\n" +
             r"    voltage = hub_drop\.resting\(voltage, peripheralState\.current\)  # fork\n" +
             r"(?:.*\n){0,2}?    power_monitor\.calculate\(voltage, ")
  m = re.search(pattern, src)
  assert m, "the hub_drop hook must sit between the voltage read and power_monitor.calculate"


def test_starviewd_passes_the_current_and_the_ram_file():
  src = open(os.path.join(BASEDIR, "openpilot/starpilot/system/starview/starviewd.py")).read()
  assert "drop_state=hub_drop.STATE" in src
  assert "hp.tick(now, ign, bool(hub.started), can_active, volts, amps)" in src
