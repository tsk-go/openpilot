"""Patch 85: the recording encoder restarted after the comma's video chip crashes mid-drive (encoder_restart.py).
Dec 1: the live-video encoder started 2 min into a drive, the recording stopped at that moment, the kernel's msm_vidc
reported SYS_ERROR 18 s later; going offroad and back on (fresh encoders) brought the video back."""
import ast
import json
import os
import signal
import threading
import time
from pathlib import Path

import pytest

from openpilot.starpilot.system.starview import car_doors, encoder_restart as er, starviewd
from openpilot.starpilot.system.starview.tests.test_starviewd_control import make_hub

ROOT = Path(__file__).resolve().parents[4]          # .../openpilot (the package)
PROCESS_CONFIG = ROOT / "system" / "manager" / "process_config.py"
LOGGERD = ROOT / "system" / "loggerd" / "loggerd.cc"


@pytest.fixture
def flag(tmp_path, monkeypatch):
  path = tmp_path / "starview_encoder_restart"
  monkeypatch.setattr(er, "FLAG", str(path))
  return path


def recovery(flag):
  logs = []
  return er.Recovery(flag=str(flag), log=logs.append), logs


class Steering:
  def __init__(self, on=True):
    self.on, self.asked = on, 0

  def __call__(self):
    self.asked += 1
    return self.on


def run(r, t0, t1, stalled, steering, onroad=True, step=1.0):
  t = t0
  while t < t1:
    r.tick(t, onroad, stalled(t) if callable(stalled) else stalled, steering)
    t += step
  return t


# --- encoderd's should_run -------------------------------------------------------------------------------------------

def test_no_flag_runs_encoderd(flag):
  assert er.encoderd_run(True, None, None) is True


def test_fresh_flag_holds_encoderd_off(flag):
  flag.write_text("1\n")
  assert er.encoderd_run(True, None, None) is False


def test_a_flag_nobody_removes_lets_encoderd_run_again(flag):
  flag.write_text("1\n")
  old = time.time() - er.FLAG_FRESH_S - 1  # noqa: TID251  file mtimes are wall clock
  os.utime(flag, (old, old))
  assert er.encoderd_run(True, None, None) is True


def test_encoderd_process_uses_encoderd_run():
  """process_config: encoderd's should_run is and_(only_onroad, encoderd_run) - upstream's own condition kept."""
  tree = ast.parse(PROCESS_CONFIG.read_text())
  assert any(isinstance(n, ast.ImportFrom) and n.module == "openpilot.starpilot.system.starview.encoder_restart" and
             [a.name for a in n.names] == ["encoderd_run"] for n in tree.body)
  calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "NativeProcess"
           and n.args and isinstance(n.args[0], ast.Constant) and n.args[0].value == "encoderd"]
  assert len(calls) == 1
  should_run = calls[0].args[3]
  assert isinstance(should_run, ast.Call) and should_run.func.id == "and_"
  assert [a.id for a in should_run.args] == ["only_onroad", "encoderd_run"]


def test_loggerd_still_takes_a_restarted_encoderd():
  """We rely on loggerd's own handling of an encoderd restart: a packet from an 'older' segment resets the offset, so
  the restarted encoderd's video goes into the segment loggerd is on. A sync that changes this must be looked at."""
  src = LOGGERD.read_text()
  assert "this can happen if you restart encoderd" in src
  assert "re.encoderd_segment_offset = -s->logger.segment();" in src


def test_the_manager_stops_and_starts_it_without_a_process_not_running(flag):
  """Upstream's manager: a should_run going false stops the process the normal way (shouldBeRunning false at once, so
  selfdrived raises no "Process Not Running"), and starts a new one when it comes back."""
  from openpilot.system.manager.process import NativeProcess, ensure_running
  from openpilot.system.manager.process_health import driving_process_failures

  p = NativeProcess("enc_restart_test", "", ["sleep", "30"], lambda *a: a[0] and er.encoderd_run(*a))

  def tick():
    ensure_running([p], True, None, None)
    st = p.get_process_state_msg()
    assert not driving_process_failures([st]), "a driving failure while encoderd restarts"
    return st

  try:
    st = tick()
    pid = st.pid
    assert st.running and st.shouldBeRunning
    flag.write_text("1\n")
    # a child forked from a full test run (other tests' threads) can hang before its exec and miss the SIGINT; the
    # manager's own SIGKILL comes 5 s after it
    deadline = time.monotonic() + 10
    while p.proc is not None and time.monotonic() < deadline:
      tick()
      time.sleep(0.05)
    assert p.proc is None
    flag.unlink()
    st = tick()
    assert st.running and st.shouldBeRunning and st.pid != pid
  finally:
    if p.proc is not None and p.proc.pid:
      os.kill(p.proc.pid, signal.SIGKILL)
      p.proc.join()


# --- Recovery --------------------------------------------------------------------------------------------------------

def test_waits_while_steering_then_restarts_and_holds_the_live_video(flag):
  r, logs = recovery(flag)
  steer = Steering(on=True)
  run(r, 0, 5, False, steer)
  assert r.state == er.OK and steer.asked == 0 and r.live_ok(5)
  t = run(r, 5, 30, True, steer)              # the stall (starviewd says so after 10 s silent); openpilot steering
  assert r.state == er.WAITING and not flag.exists() and not r.live_ok(t)
  assert r.report() == "waiting"
  steer.on = False                            # disengaged / in Park
  r.tick(t, True, True, steer)
  assert r.state == er.RESTARTING and flag.exists() and r.restarts == 1
  assert r.report() == "restarting"
  t = run(r, t + 1, t + 1 + er.HOLD_S, True, steer)
  assert r.state == er.CHECKING and not flag.exists()
  r.tick(t, True, False, steer)               # video back
  assert r.state == er.OK and r.report() == ""
  assert not r.live_ok(t + er.SETTLE_S - 1) and r.live_ok(t + er.SETTLE_S)
  assert any("output back" in ln for ln in logs)


def test_one_more_try_then_failed(flag):
  r, logs = recovery(flag)
  steer = Steering(on=False)
  t = run(r, 0, 3, True, steer)
  assert r.state in (er.RESTARTING, er.CHECKING) and r.restarts == 1
  t = run(r, t, t + er.HOLD_S + er.WAIT_S + 2, True, steer)
  assert r.restarts == 2
  t = run(r, t, t + er.HOLD_S + er.WAIT_S + 2, True, steer)
  assert r.state == er.FAILED and r.report() == "failed" and not flag.exists()
  run(r, t, t + 60, True, steer)
  assert r.restarts == 2 and not r.live_ok(t + 60)
  assert any("reboot" in ln for ln in logs)


def test_back_by_itself_while_waiting(flag):
  r, _ = recovery(flag)
  steer = Steering(on=True)
  run(r, 0, 3, True, steer)
  r.tick(3, True, False, steer)
  assert r.state == er.OK and r.restarts == 0 and not flag.exists()
  assert not r.live_ok(4) and r.live_ok(3 + er.SETTLE_S)


def test_a_second_crash_keeps_the_live_video_off_until_the_car_turns_off(flag):
  r, _ = recovery(flag)
  steer = Steering(on=False)
  for _ in range(2):
    t = run(r, 0 if r.crashes == 0 else 200, (0 if r.crashes == 0 else 200) + 2, True, steer)
    t = run(r, t, t + er.HOLD_S + 1, True, steer)
    r.tick(t, True, False, steer)
    assert r.state == er.OK
  assert r.crashes == 2 and r.live_off_drive
  assert not r.live_ok(t + 3600) and r.report() == "live_off"
  r.tick(t + 3601, False, False, steer)       # car off
  assert r.state == er.OK and r.crashes == 0 and r.live_ok(t + 3602) and r.report() == ""


def test_car_off_mid_restart_lets_encoderd_go(flag):
  r, _ = recovery(flag)
  steer = Steering(on=False)
  run(r, 0, 2, True, steer)
  assert flag.exists()
  r.tick(2, False, True, steer)
  assert not flag.exists() and r.state == er.OK and r.restarts == 0


def test_cant_write_the_flag_waits(tmp_path):
  r = er.Recovery(flag=str(tmp_path / "no" / "such" / "dir" / "flag"), log=lambda m: None)
  r.tick(0, True, True, lambda: False)
  assert r.state == er.WAITING and r.restarts == 0


def test_paths():
  assert er.FLAG == "/dev/shm/starview_encoder_restart"
  assert er.DRIVER_DOOR == car_doors.DRIVER_DOOR


# --- starviewd -------------------------------------------------------------------------------------------------------

def live_hub(onroad=True):
  hub = make_hub(onroad=onroad, started=onroad)
  hub.lock = threading.Lock()
  hub.data_clients = []
  hub.video_clients = {c: set() for c in starviewd.VIDEO_CAMS}
  hub.video_clients["road"].add(object())     # the tablet's Scene detector / camera view wants video
  hub.drive_hold = False
  hub.live_off_at = None
  hub._ensure_sockets = lambda: None
  hub.enc_fix = er.Recovery(flag="/nonexistent/flag", log=lambda m: None)
  return hub


def test_a_stall_turns_the_live_video_off_at_once():
  hub = live_hub()
  hub.recompute_wanted()
  assert hub.live and hub.params.values["IsLiveStreaming"] is True
  hub.enc_stall_s = 12.0
  hub.last_raw = {}
  hub.encoder_fix_tick(time.monotonic(), True)  # can't tell whether steering (no selfdriveState): waits
  assert hub.enc_fix.state == er.WAITING
  assert not hub.live and hub.params.values["IsLiveStreaming"] is False   # no 10 min hold


def test_the_live_video_comes_back_after_the_settle_time(monkeypatch):
  hub = live_hub()
  now = [1000.0]
  monkeypatch.setattr(starviewd.time, "monotonic", lambda: now[0])
  hub.enc_fix.state, hub.enc_fix.recovered_at = er.OK, now[0]
  hub._enc_live_ok = False
  hub.recompute_wanted()
  assert not hub.live
  now[0] += er.SETTLE_S + 1
  hub.encoder_fix_tick(now[0], True)
  assert hub.live and hub.params.values["IsLiveStreaming"] is True


def test_steering_now(monkeypatch, tmp_path):
  from openpilot.cereal import messaging
  hub = live_hub()
  door = tmp_path / "door"
  monkeypatch.setattr(er, "DRIVER_DOOR", str(door))
  hub.last_raw = {}
  monkeypatch.setattr(hub, "_aol_steering", lambda: False)
  assert hub._steering_now() is False                      # no tablet stream: IsEngaged off, no AOL
  hub.params.values["IsEngaged"] = True
  assert hub._steering_now() is True                       # hardwared's copy of selfdriveState.enabled
  hub.params.values["IsEngaged"] = False
  monkeypatch.setattr(hub, "_aol_steering", lambda: True)
  assert hub._steering_now() is True                       # Always On Lateral steering
  door.write_text(json.dumps({"park": True}))
  assert hub._steering_now() is False                      # in Park nothing steers
  door.write_text(json.dumps({"park": False}))

  def cc(enabled, lat, lon):
    m = messaging.new_message("carControl")
    m.carControl.enabled, m.carControl.latActive, m.carControl.longActive = enabled, lat, lon
    return m.to_bytes()

  monkeypatch.setattr(hub, "_aol_steering", lambda: pytest.fail("the fresh carControl decides"))
  for enabled, lat, lon, want in [(False, False, False, False), (True, True, True, True), (False, True, False, True),
                                  (True, False, True, True)]:
    hub.last_raw = {"carControl": (time.monotonic(), cc(enabled, lat, lon))}
    assert hub._steering_now() is want
  hub.last_raw = {"carControl": (time.monotonic() - 5, cc(False, False, False))}
  monkeypatch.setattr(hub, "_aol_steering", lambda: True)
  assert hub._steering_now() is True                       # stale: the other checks


def test_always_on_lateral_alone_lets_it_restart_at_a_stop(monkeypatch, tmp_path):
  """Patch 88 (Dec 2): with AOL on all drive (cruise not set) the restart waited for Park. At a stop AOL has nothing to
  steer; engaged, a stop still waits (openpilot holds the van)."""
  from openpilot.cereal import messaging
  hub = live_hub()
  monkeypatch.setattr(er, "DRIVER_DOOR", str(tmp_path / "door"))

  def cc(enabled, lat, lon):
    m = messaging.new_message("carControl")
    m.carControl.enabled, m.carControl.latActive, m.carControl.longActive = enabled, lat, lon
    return m.to_bytes()

  def cs(v, standstill=False):
    m = messaging.new_message("carState")
    m.carState.vEgo, m.carState.standstill = v, standstill
    return m.to_bytes()

  now = time.monotonic()
  for control, state, want in [
      (cc(False, True, False), cs(8.5), True),             # AOL steering at 19 mph: wait
      (cc(False, True, False), cs(0.0, True), False),      # AOL at a light: restart now
      (cc(False, True, False), cs(0.1), False),
      (cc(False, True, False), None, True),                # no speed from the tablet: wait
      (cc(True, True, True), cs(0.0, True), True),         # engaged, stopped: openpilot holds the van - wait
      (cc(False, False, True), cs(0.0, True), True),
  ]:
    hub.last_raw = {"carControl": (now, control)}
    if state is not None:
      hub.last_raw["carState"] = (now, state)
    assert hub._steering_now() is want
  hub.last_raw = {"carControl": (now, cc(False, True, False)), "carState": (now - 5, cs(0.0, True))}
  assert hub._steering_now() is True                       # stale speed: wait
  # without the tablet's carControl: the AOL check, and the same stop rule
  monkeypatch.setattr(hub, "_aol_steering", lambda: True)
  hub.last_raw = {"carState": (now, cs(0.0, True))}
  assert hub._steering_now() is False
  hub.last_raw = {"carState": (now, cs(8.5))}
  assert hub._steering_now() is True
  hub.params.values["IsEngaged"] = True
  hub.last_raw = {"carState": (now, cs(0.0, True))}
  assert hub._steering_now() is True


# --- encoderd: the live encoder's segments (patch 87, fork fix 9) --------------------------------------------------

ENCODERD = ROOT / "system" / "loggerd" / "encoderd.cc"
LIVE_BASE = "if (live) { uint32_t unset = 0; s->start_frame_id.compare_exchange_strong(unset, extra.frame_id); }"


def test_encoderd_live_segments_count_from_the_first_frame():
  """Upstream's d832394fe (Nov 28) lets the live encoders skip sync_encoders, which was what set start_frame_id: left
  at 0, a live video started N minutes into a drive closed and reopened its chip sessions N times on N back-to-back
  frames (rotation catching up with frame_id / 1200) - the moment the video chip crashed on Dec 1 and Dec 2. Our line
  sets the base at the live encoder's first frame, as the sync did, right after the skipped sync."""
  src = ENCODERD.read_text()
  assert "const bool live = std::all_of(" in src
  sync = "if (!live && !sync_encoders(s, cam_info.stream_type, extra.frame_id)) {\n        continue;\n      }\n"
  assert sync + "      " + LIVE_BASE in src
  assert "extra.frame_id >= ((cur_seg + 1) * frames_per_seg) + s->start_frame_id" in src   # the rotation it feeds
  assert src.index(LIVE_BASE) < src.index("// do rotation if required")

