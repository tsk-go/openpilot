import json
import threading
from types import SimpleNamespace

import pytest

from openpilot.starpilot.system.starview import starviewd


class FakeParams:
  def __init__(self, values=None):
    self.values = dict(values or {})
    self.reads = 0

  def get(self, key, encoding=None):
    self.reads += 1
    return self.values.get(key)

  def get_bool(self, key):
    return bool(self.values.get(key, False))

  def put_bool(self, key, value):
    self.values[key] = bool(value)

  def put_bool_nonblocking(self, key, value):
    self.put_bool(key, value)


class FakeOps:
  def info(self):
    return {}

  def _locked(self, key):
    return False


def make_hub(onroad=False, started=False, engaged=False):
  hub = object.__new__(starviewd.Hub)
  hub.params = FakeParams({"IsOffroad": not onroad})   # 7.0: no IsOnroad, onroad = not IsOffroad
  hub.params_mem = FakeParams()
  hub.started = started
  hub.engaged = engaged
  hub.ops = FakeOps()
  hub.aol_active = False
  hub._aol_t = float("-inf")
  hub._aol_sock = None
  hub._snap_lock = threading.Lock()
  hub._snap = None
  hub._snap_t = 0.0
  hub._info = {}
  hub._info_t = 0.0
  hub.enc_stall_s = 0.0
  hub.openpilot_down = False
  hub._ds_sock = FakeSock()
  hub._ds_t = 0.0
  hub.live = False
  hub._param_keys = None
  hub._ble_until = 0.0
  hub._locks = {"mtime": None, "doors": None}
  return hub


class FakeSock:
  def __init__(self):
    self.pending = []

  def receive(self, non_blocking=False):
    return self.pending.pop(0) if self.pending else None


@pytest.fixture
def reboots(monkeypatch):
  calls = []

  class FakeTimer:
    def __init__(self, delay, fn):
      calls.append(fn)

    def start(self):
      pass

  monkeypatch.setattr(starviewd.threading, "Timer", FakeTimer)
  return calls


@pytest.mark.parametrize("onroad,started", [(True, False), (False, True), (True, True)])
def test_reboot_refused_while_car_is_on(reboots, onroad, started):
  hub = make_hub(onroad=onroad, started=started)
  ack = hub.control({"action": "reboot"})
  assert ack["ok"] is False
  assert reboots == []
  assert "DoUserReboot" not in hub.params.values


def test_reboot_allowed_offroad(reboots):
  hub = make_hub()
  ack = hub.control({"action": "reboot"})
  assert ack["ok"] is True
  assert len(reboots) == 1


def test_drive_state_refused_while_engaged(monkeypatch):
  hub = make_hub(onroad=True, started=True, engaged=True)
  monkeypatch.setattr(hub, "_aol_steering", lambda: False)
  ack = hub.control({"action": "drive_state", "mode": "offroad"})
  assert ack["ok"] is False
  assert "ForceOffroad" not in hub.params.values


def test_drive_state_refused_while_always_on_lateral_steers(monkeypatch):
  # AOL steers with openpilot disengaged: going offroad would drop the steering mid-drive
  hub = make_hub(onroad=True, started=True)
  monkeypatch.setattr(hub, "_aol_steering", lambda: True)
  ack = hub.control({"action": "drive_state", "mode": "offroad"})
  assert ack["ok"] is False and "Always On Lateral" in ack["error"]
  assert "ForceOffroad" not in hub.params.values


def test_drive_state_allowed_when_disengaged_even_while_driving(monkeypatch):
  # as in StarPilot's own settings: no Park needed once openpilot isn't steering or driving at all
  hub = make_hub(onroad=True, started=True)
  monkeypatch.setattr(hub, "_aol_steering", lambda: False)
  asked = []
  monkeypatch.setattr(starviewd, "drive_state_request", lambda p, mode: asked.append(mode) or {"ok": True, "mode": mode})
  ack = hub.control({"action": "drive_state", "mode": "offroad"})
  assert ack["ok"] is True
  assert asked == ["offroad"]              # 7.0's drive state owner records it (starpilot/drive_state)


def test_drive_state_default_is_auto(monkeypatch):
  hub = make_hub()
  monkeypatch.setattr(hub, "_aol_steering", lambda: False)
  asked = []
  monkeypatch.setattr(starviewd, "drive_state_request", lambda p, mode: asked.append(mode) or {"ok": True})
  hub.control({"action": "drive_state", "mode": "default"})
  assert asked == ["auto"]


@pytest.mark.parametrize("onroad,started", [(True, False), (False, True)])
def test_update_install_refused_while_the_car_is_on(onroad, started):
  hub = make_hub(onroad=onroad, started=started)
  assert hub.control({"action": "update_install"})["ok"] is False
  assert "DoReboot" not in hub.params.values


@pytest.mark.parametrize("action", ["power_off", "reset_calibration", "reset_dm"])
def test_restarting_actions_refused_while_always_on_lateral_steers(monkeypatch, action):
  hub = make_hub(onroad=True, started=True)
  monkeypatch.setattr(hub, "_aol_steering", lambda: True)
  assert hub.control({"action": action})["ok"] is False
  assert "DoShutdown" not in hub.params.values and "OnroadCycleRequested" not in hub.params.values


class FakeAolSock:
  def __init__(self, aol=None, fail=False):
    self.aol, self.fail, self.reads = aol, fail, 0


def test_aol_state(monkeypatch, clock):
  hub = make_hub()
  assert hub._aol_steering() is False and hub._aol_sock is None          # offroad: nothing read
  hub = make_hub(onroad=True, started=True)
  hub.aol_active, hub._aol_t = True, clock[0]                              # fresh from the tablet's stream
  assert hub._aol_steering() is True and hub._aol_sock is None
  reads = []

  def fake_sub(name, **kw):
    assert name == "aolAxisState"                                          # never another carState / carControl reader
    return FakeAolSock()

  def fake_recv(sock):
    reads.append(1)
    if fake_recv.fail:
      raise RuntimeError("msgq")
    return None if fake_recv.aol is None else SimpleNamespace(aolAxisState=SimpleNamespace(lateralActive=fake_recv.aol))
  monkeypatch.setattr(starviewd.messaging, "sub_sock", fake_sub)
  monkeypatch.setattr(starviewd.messaging, "recv_one", fake_recv)
  clock[0] += hub.AOL_FRESH_S + 1                                         # stream stale: read it directly
  fake_recv.fail, fake_recv.aol = False, False
  assert hub._aol_steering() is False
  fake_recv.aol = True
  assert hub._aol_steering() is True
  fake_recv.aol = None                                                     # no aolAxisState: AOL not running, nothing steers
  assert hub._aol_steering() is False
  fake_recv.fail = True                                                    # can't tell: refuse
  assert hub._aol_steering() is True
  assert len(reads) == 4


def test_params_snapshot_is_shared_between_tablets(monkeypatch):
  hub = make_hub()
  now = [100.0]
  monkeypatch.setattr(starviewd.time, "monotonic", lambda: now[0])
  first = hub.params_snapshot()
  reads = hub.params.reads
  assert hub.params_snapshot() is first  # a second tablet in the same second: no new reads
  assert hub.params.reads == reads

  hub.invalidate_params_snapshot()  # after a control action the next snapshot is fresh
  assert hub.params_snapshot() is not first

  now[0] += 1.0
  third = hub.params_snapshot()
  assert hub.params.reads > reads
  assert third is not first


@pytest.fixture
def clock(monkeypatch):
  now = [1000.0]
  monkeypatch.setattr(starviewd.time, "monotonic", lambda: now[0])
  return now


def test_openpilot_stopped_forgets_the_car_state_it_left(reboots, clock):
  # openpilot stopped while the car was on (e.g. `sudo systemctl stop comma` for a CAN scan): IsOnroad stays "1"
  hub = make_hub(onroad=True, started=True, engaged=True)
  hub._ds_t = clock[0]
  hub.openpilot_tick()
  assert not hub.openpilot_down
  assert hub.control({"action": "reboot"})["ok"] is False

  clock[0] += hub.OPENPILOT_DOWN_S + 1  # no deviceState any more
  hub.openpilot_tick()
  assert hub.openpilot_down
  assert (hub.started, hub.engaged, hub._onroad()) == (False, False, False)
  assert hub.control({"action": "reboot"})["ok"] is True

  hub._ds_sock.pending.append(b"deviceState")  # openpilot is back
  hub.openpilot_tick()
  assert not hub.openpilot_down
  assert hub._onroad()


def test_power_off_works_while_openpilot_is_stopped(reboots, clock):
  hub = make_hub()
  hub.openpilot_down = True
  assert hub.control({"action": "power_off"})["ok"] is True
  assert len(reboots) == 1  # direct shutdown timer: the manager isn't there to read DoShutdown
  assert "DoShutdown" not in hub.params.values


def test_power_off_goes_through_openpilot_while_it_runs(reboots):
  hub = make_hub()
  hub.control({"action": "power_off"})
  assert hub.params.values["DoShutdown"] is True
  assert reboots == []


def test_live_video_is_asked_for_again_after_openpilot_restarts(monkeypatch, clock):
  hub = make_hub(onroad=True, started=True)
  hub._ds_t = clock[0]
  hub.live = True  # a tablet is watching; openpilot just restarted and cleared IsLiveStreaming
  asked = []
  monkeypatch.setattr(hub, "recompute_wanted", lambda: asked.append(hub.live))
  hub.openpilot_tick()
  assert asked == [False]  # recompute runs with live reset, so it writes IsLiveStreaming again

  hub.params.values["IsLiveStreaming"] = True
  asked.clear()
  hub.openpilot_tick()
  assert asked == []


def test_galaxy_pairing_goes_through_local_galaxy():
  from openpilot.starpilot.system.starview import galaxy_local
  calls = []

  def call(path, cookie="", payload=None, deadline=0):
    calls.append((path, payload))
    if path == "/api/auth/session":
      return 200, {"authenticated": True, "localAccess": True}, "galaxy_session=abc"
    if path == "/api/galaxy/pair":
      return (400, {"error": "Use at least 8 characters"}, "") if len(payload["password"]) < 8 else (200, {}, "")
    if path == "/api/galaxy/status":
      return 200, {"paired": True, "url": "https://galaxy.firestar.link/ABCDEFGHijklmnop"}, ""
    return 404, {}, ""

  r = galaxy_local.remote("pair", "short", call=call)
  assert not r["ok"] and r["error"] == "Use at least 8 characters"
  r = galaxy_local.remote("pair", "long enough", call=call)
  assert r["ok"] and r["paired"] and r["url"].endswith("ABCDEFGHijklmnop")
  assert ("/api/galaxy/pair", {"password": "long enough"}) in calls
  assert galaxy_local.remote("status", call=lambda *a, **k: (_ for _ in ()).throw(OSError("refused")))["error"] == "Local Galaxy is unavailable"


def test_galaxy_status_keeps_one_local_session(monkeypatch):
  # Galaxy keeps 64 sessions and drops the oldest: a new one per check would log the phone out of Galaxy
  from openpilot.starpilot.system.starview import galaxy_local
  monkeypatch.setattr(galaxy_local, "_cookie", "")
  minted, seen = [], []

  def call(path, cookie="", payload=None, deadline=0):
    if path == "/api/auth/session":
      seen.append(cookie)
      if not cookie:
        minted.append(1)
        cookie = f"galaxy_session=t{len(minted)}"
      return 200, {"authenticated": True, "localAccess": True}, cookie
    return 200, {"paired": False}, ""

  for _ in range(5):
    assert galaxy_local.remote("status", call=call)["ok"]
  assert len(minted) == 1 and seen[1:] == ["galaxy_session=t1"] * 4


class _Loop:
  def __init__(self):
    self.calls = []

  def call_soon_threadsafe(self, fn, *args):
    self.calls.append(args)


def gpu_hub(state):
  hub = object.__new__(starviewd.Hub)
  hub.started, hub.lock, hub.data_clients, hub.live = True, threading.Lock(), set(), False
  hub.state = [state]
  hub._replaying = lambda: False
  hub._chestnut_display = lambda: {"ChestnutState": hub.state[0]}
  hub.events = []
  hub.recompute_wanted = lambda: hub.events.append("wanted")
  hub._video_resync = lambda: hub.events.append("resync")
  hub.invalidate_params_snapshot = lambda: None
  return hub


def test_tablet_steps_back_while_the_big_model_loads():
  hub = gpu_hub("loading")
  hub.gpu_quiet_tick(10.0)
  assert hub.gpu_quiet and hub.events == ["wanted"]
  hub.gpu_quiet_tick(10.2)                       # checked twice a second
  hub.state[0] = "active"                        # green: the video comes back at once, from a keyframe
  hub.gpu_quiet_tick(11.0)
  assert not hub.gpu_quiet and hub.events == ["wanted", "wanted", "resync"]
  hub.state[0] = "loading"
  hub.gpu_quiet_tick(20.0)
  assert hub.gpu_quiet
  hub.gpu_quiet_tick(20.0 + starviewd.Hub.GPU_QUIET_MAX_S + 1)   # stuck "loading": not longer than 3 minutes
  assert not hub.gpu_quiet
  hub.gpu_quiet_tick(20.0 + starviewd.Hub.GPU_QUIET_MAX_S + 2)
  assert not hub.gpu_quiet
  hub.started = False                            # parked: nothing to hold back
  hub.state[0] = "loading"
  hub.gpu_quiet_tick(1000.0)
  assert not hub.gpu_quiet


def test_while_loading_no_video_and_data_at_5_hz():
  hub = gpu_hub("loading")
  hub.loop, hub.gpu_quiet = _Loop(), True
  c = SimpleNamespace(rates={"carState": 0, "modelV2": 20.0}, last_sent={"carState": 0.0, "modelV2": 0.0}, sent=0, push=None)
  hub.data_clients = [c]
  for i in range(100):                           # 1 s of 100 Hz carState and 20 Hz modelV2
    t = 1.0 + i / 100
    hub._fanout_data("carState", [b"x"], t)
    if i % 5 == 0:
      hub._fanout_data("modelV2", [b"m"], t)
  assert 5 <= c.sent <= 12
  hub.video_clients = {"road": {object()}}
  hub._fanout_video("narrowRoadEncodeData", [b"frame"])     # dropped before parsing
  hub.gpu_quiet = False
  hub.loop.calls.clear()
  c.sent = 0
  for i in range(100):
    hub._fanout_data("carState", [b"x"], 3.0 + i / 100)
  assert c.sent == 100


def test_nav_preview_never_takes_the_request_number_for_a_mapbox_place():
  hub = make_hub()
  got = []
  hub.nav = SimpleNamespace(preview=lambda place, origin: got.append((place, origin)) or {"ok": True})
  # the tablet's DataClient sends its request number as "id" with every action
  hub.control({"action": "nav_preview", "id": "r12", "name": "Work", "latitude": 40.6, "longitude": -73.8, "origin": {"latitude": 40.5, "longitude": -73.9}})
  assert got[-1] == ({"name": "Work", "latitude": 40.6, "longitude": -73.8}, {"latitude": 40.5, "longitude": -73.9})
  hub.control({"action": "nav_preview", "id": "r13", "placeId": "poi/1", "searchId": "s1", "name": "Starbucks"})
  assert got[-1][0] == {"name": "Starbucks", "searchId": "s1", "id": "poi/1"}


def _slc_receiver(tmp_path, monkeypatch):
  from openpilot.starpilot.system.starport.projection_slc_action import SlcActionReceiver
  path = tmp_path / "slc.sock"
  monkeypatch.setattr(starviewd, "SLC_ACTION_SOCKET", str(path))
  return SlcActionReceiver(path)


def test_slc_action_reaches_the_native_ui_as_the_car_screens_tap(tmp_path, monkeypatch):
  from openpilot.starpilot.ui.onroad_state import SlcActionKind, SlcUiRequest
  receiver = _slc_receiver(tmp_path, monkeypatch)
  try:
    hub = make_hub(onroad=True, started=True)
    ack = hub.control({"action": "slc_action", "id": "r1", "kind": "accept", "session": "s-1", "decision": 7,
                       "presentation": 9, "speed": 17.8816})
    assert ack == {"ok": True}
    assert receiver.drain() == [SlcUiRequest(SlcActionKind.ACCEPT, "s-1", 7, 9, 17.8816)]
    assert hub.control({"action": "slc_action", "kind": "adopt", "session": "s-1", "decision": 0, "presentation": 9,
                        "speed": 13.4})["ok"]
    assert receiver.drain()[0].kind == SlcActionKind.ADOPT
  finally:
    receiver.close()


@pytest.mark.parametrize("bad", [
  {"kind": "delete", "session": "s", "decision": 1, "presentation": 1, "speed": 10},
  {"kind": "accept", "session": "", "decision": 1, "presentation": 1, "speed": 10},
  {"kind": "accept", "session": "s", "decision": 1, "presentation": 0, "speed": 10},
  {"kind": "accept", "session": "s", "decision": 1, "presentation": 1, "speed": float("nan")},
  {"kind": "accept", "session": "s", "decision": "x", "presentation": 1, "speed": 10},
  {"kind": "accept", "session": "s", "decision": 1, "presentation": 1},
])
def test_slc_action_refuses_malformed_taps(tmp_path, monkeypatch, bad):
  receiver = _slc_receiver(tmp_path, monkeypatch)
  try:
    hub = make_hub(onroad=True, started=True)
    assert hub.control({"action": "slc_action", **bad})["ok"] is False
    assert receiver.drain() == []
  finally:
    receiver.close()


def test_slc_action_only_while_driving(tmp_path, monkeypatch):
  receiver = _slc_receiver(tmp_path, monkeypatch)
  try:
    ack = make_hub().control({"action": "slc_action", "kind": "accept", "session": "s", "decision": 1, "presentation": 1, "speed": 10})
    assert ack["ok"] is False and receiver.drain() == []
  finally:
    receiver.close()


def test_slc_action_without_the_native_ui_says_so(tmp_path, monkeypatch):
  monkeypatch.setattr(starviewd, "SLC_ACTION_SOCKET", str(tmp_path / "nobody.sock"))
  ack = make_hub(onroad=True, started=True).control({"action": "slc_action", "kind": "accept", "session": "s", "decision": 1,
                                                     "presentation": 1, "speed": 10})
  assert ack["ok"] is False and "speed limit" in ack["error"]


def test_the_tablet_gets_the_side_view_settings():
  hub = make_hub(onroad=True, started=True)
  hub.params.values.update({"PIPPreviewEnabled": True, "PIPPreviewShowOnBlinker": True,
                            "PIPPreviewMask": {"width": 1928, "height": 1208, "crop_size": 580, "center_left": [315, 548], "center_right": None}})
  hub._param_keys = {"PIPPreviewEnabled", "PIPPreviewShowOnBlinker", "PIPPreviewMask", "PIPPreviewShowOnBSM", "PIPPreviewInvert"}
  hub._chestnut_display = dict
  hub._model_label = lambda: ""
  p = hub._build_params_snapshot()["p"]
  assert p["PIPPreviewEnabled"] is True and p["PIPPreviewMask"]["center_right"] is None


def test_slc_action_kinds_match_the_native_ui():
  from openpilot.starpilot.ui.onroad_state import SlcActionKind
  from openpilot.starpilot.system.starport.projection_slc_action import DEFAULT_SOCKET
  assert set(starviewd.SLC_ACTION_KINDS) == {k.value for k in SlcActionKind}
  assert starviewd.SLC_ACTION_SOCKET == DEFAULT_SOCKET


def test_storage_shows_the_running_copy_and_ignores_a_dead_one(tmp_path, monkeypatch):
  import json
  import os
  prog = tmp_path / "progress.json"
  monkeypatch.setattr(starviewd, "LOG_ARCHIVE_PROGRESS", str(prog))
  prog.write_text(json.dumps({"pid": os.getpid(), "phase": "copying", "total_bytes": 10, "done_bytes": 4}))
  assert starviewd.storage_info()["stick"]["progress"]["done_bytes"] == 4
  prog.write_text(json.dumps({"pid": 2 ** 22 + 12345, "phase": "copying"}))
  assert "progress" not in starviewd.storage_info()["stick"]


def test_door_asks_card_and_reports_its_answer(tmp_path, monkeypatch):
  import json
  import threading as th
  import time as tm
  req, res = tmp_path / "req", tmp_path / "res"
  monkeypatch.setattr(starviewd, "DOOR_REQUEST", str(req))
  monkeypatch.setattr(starviewd, "DOOR_RESULT", str(res))
  hub = make_hub(onroad=True, started=True)
  seen = []
  def card():
    for _ in range(50):
      if req.exists():
        seen.append(req.read_text())
        req.unlink()
        res.write_text(json.dumps({"result": "lock: confirmed", "time": tm.time()}))  # noqa: TID251  card writes wall-clock times
        return
      tm.sleep(0.02)
  th.Thread(target=card).start()
  assert hub.control({"action": "door", "cmd": "lock"}) == {"ok": True, "result": "lock: confirmed"}
  assert seen == ["lock horn"]
  # StarLock's horn pattern, in ms, goes to card in 10 ms frames
  th.Thread(target=card).start()
  assert hub.control({"action": "door", "cmd": "lock", "beeps": [3, 150, 300]})["ok"]
  assert seen[-1] == "lock horn 3x15x30"
  assert hub.control({"action": "door", "cmd": "lock", "beeps": [9, 150, 300]})["error"] == "bad horn pattern"
  assert hub.control({"action": "door", "cmd": "lock", "beeps": [2, 5000, 300]})["error"] == "bad horn pattern"
  assert hub.control({"action": "door", "cmd": "lock", "beeps": {"n": 2}})["error"] == "bad horn pattern"
  assert not hub.control({"action": "door", "cmd": "open"})["ok"]
  assert not make_hub(onroad=False, started=False).control({"action": "door", "cmd": "lock"})["ok"]


def test_auto_wipers_widget_settings_and_status(tmp_path, monkeypatch):
  """The tablet's wipers widget (fork patch 99): settings read / changed while driving, the watcher's status trimmed for
  the widget and laid over the \"i\" block (live_info), nothing when it isn't running."""
  import json
  import time as tm
  from openpilot.starpilot.system.starview import auto_wipers
  for name in ("MODE_PATH", "SETTINGS_PATH", "STATUS_PATH", "STALK_PATH", "PICK_PATH"):
    monkeypatch.setattr(auto_wipers, name, str(tmp_path / name.lower()))
  from types import SimpleNamespace
  hub = make_hub(onroad=True, started=True)
  hub._edge_t, hub._wipers_t, hub.wipers, hub.last_raw, hub.replay = 0.0, 0.0, None, {}, None
  hub.edge_cues = SimpleNamespace(update=lambda raw, now: starviewd.border_cues.NONE)
  hub.conf_state = SimpleNamespace(update=lambda raw, now: (starviewd.confidence.NONE, None))
  r = hub.control({"action": "auto_wipers"})
  assert r["ok"] and r["settings"] == auto_wipers.DEFAULTS and r["status"] is None
  r = hub.control({"action": "auto_wipers", "op": "set", "mode": "auto", "sens": 7, "max": "lo"})
  assert r["ok"] and r["settings"]["mode"] == "auto" and r["settings"]["sens"] == 7 and r["settings"]["max"] == "lo"
  assert auto_wipers.load_settings()["mode"] == "auto"
  assert not hub.control({"action": "auto_wipers", "op": "set", "sens": 99})["ok"]
  assert not hub.control({"action": "auto_wipers", "op": "nope"})["ok"]
  (tmp_path / "status_path").write_text(json.dumps({"t": tm.time(), "m": "auto", "st": "single", "lv": 3, "iv": 7.0,  # noqa: TID251
                                                    "wet": 0.1, "thr": 0.18, "wpm": 8.0, "extra": 1}))
  hub.edge_tick(1e6)
  assert hub.live_info()["wip"] == {"m": "auto", "st": "single", "lv": 3, "iv": 7.0, "wet": 0.1, "thr": 0.18, "wpm": 8.0}
  assert hub.control({"action": "auto_wipers"})["status"]["st"] == "single"
  (tmp_path / "status_path").write_text(json.dumps({"t": tm.time() - 10, "m": "auto", "st": "lo"}))  # noqa: TID251  stale
  hub.edge_tick(2e6)
  assert hub.live_info()["wip"] is None
  assert starviewd._wip_key({"m": "auto", "st": "lo", "lv": 5, "iv": None, "wet": 0.3}) == ("auto", "lo", 5, None)
  assert starviewd._wip_key(None) is None


def test_wipe_asks_card_parked_or_driving(tmp_path, monkeypatch):
  """One wipe (fork patch 97): the same path as the doors, any gear, while openpilot is on."""
  import json
  import threading as th
  import time as tm
  req, res = tmp_path / "req", tmp_path / "res"
  monkeypatch.setattr(starviewd, "DOOR_REQUEST", str(req))
  monkeypatch.setattr(starviewd, "DOOR_RESULT", str(res))
  seen = []
  def card(result):
    for _ in range(50):
      if req.exists():
        seen.append(req.read_text())
        req.unlink()
        res.write_text(json.dumps({"result": result, "time": tm.time()}))  # noqa: TID251  card writes wall-clock times
        return
      tm.sleep(0.02)
  hub = make_hub(onroad=True, started=True)
  th.Thread(target=card, args=("wipe front: confirmed",)).start()
  assert hub.control({"action": "wipe"}) == {"ok": True, "result": "wipe front: confirmed"}
  th.Thread(target=card, args=("wipe rear: refused by the car (code 22)",)).start()
  r = hub.control({"action": "wipe", "wiper": "rear"})
  assert not r["ok"] and r["error"] == "wipe rear: refused by the car (code 22)"
  th.Thread(target=card, args=("wipe fast: confirmed",)).start()
  assert hub.control({"action": "wipe", "wiper": "fast", "seconds": 3})["ok"]
  assert seen == ["wipe front", "wipe rear", "wipe fast 3"]
  assert hub.control({"action": "wipe", "wiper": "side"})["error"] == "bad wiper"
  for bad in (0.1, 11, "x", [3]):
    assert hub.control({"action": "wipe", "seconds": bad})["error"] == "bad seconds"
  assert not make_hub(onroad=False, started=False).control({"action": "wipe"})["ok"]


def test_autolock_settings_action(tmp_path, monkeypatch):
  from openpilot.starpilot.system.starview import autolock
  monkeypatch.setattr(autolock, "CONFIG", str(tmp_path / "autolock.json"))
  monkeypatch.setattr(autolock.load_config, "__defaults__", (str(tmp_path / "autolock.json"),))
  monkeypatch.setattr(autolock.save_config, "__defaults__", (str(tmp_path / "autolock.json"),))
  hub = make_hub(onroad=True, started=True)
  hub.autolock = autolock.AutoLock(lambda *a: {"ok": True}, lambda: -50, str(tmp_path / "autolock.json"), str(tmp_path / "door"))
  hub.phone_signal = type("S", (), {"latest": staticmethod(lambda: -61)})()
  r = hub.control({"action": "autolock"})
  assert r["ok"] and r["config"]["lock"] is False and r["status"]["phase"] == "idle"
  r = hub.control({"action": "autolock", "set": {"lock": True, "lock_dbm": -55}})
  assert r["ok"] and r["config"]["lock"] is True and r["config"]["lock_dbm"] == -55
  assert hub.control({"action": "autolock"})["config"]["lock_dbm"] == -55
  assert not hub.control({"action": "autolock", "set": {"lock_dbm": 5}})["ok"]
  assert hub.control({"action": "autolock_rssi"}) == {"ok": True, "dbm": -61}


def _device_state(started):
  from openpilot.cereal import messaging
  m = messaging.new_message("deviceState")
  m.deviceState.started = started
  return m.to_bytes()


def test_started_is_followed_without_a_tablet_and_bluetooth_stays_30_min(clock):
  hub = make_hub()
  hub._ds_sock.pending.append(_device_state(True))
  hub.openpilot_tick()
  assert hub.started and hub.ble_wanted()
  hub._ds_sock.pending.append(_device_state(False))     # car off
  hub.openpilot_tick()
  assert not hub.started and hub.ble_wanted()
  clock[0] += hub.BLE_AFTER_OFF_S - 1
  assert hub.ble_wanted()
  clock[0] += 2
  assert not hub.ble_wanted()


def test_window_close_only_with_the_car_off():
  hub = make_hub(onroad=True, started=True)
  held = []
  hub.blinker = SimpleNamespace(window=lambda hold: held.append(hold) or {"ok": True, "held": hold})
  assert hub.control({"action": "window", "hold": True})["error"].startswith("Windows close with the car off")
  assert hub.control({"action": "window", "hold": False}) == {"ok": True, "held": False}   # letting go always works
  hub.started = False
  assert hub.control({"action": "window", "hold": True}) == {"ok": True, "held": True}
  assert held == [False, True]

  def gone(hold):
    raise RuntimeError("Pico relay box not found (no /dev/ttyACM*) - is it plugged into the comma?")
  hub.blinker = SimpleNamespace(window=gone)
  assert hub.control({"action": "window", "hold": True})["error"].startswith("Pico relay box not found")


def test_lock_state_from_card(tmp_path, monkeypatch):
  import json
  path = tmp_path / "locks"
  monkeypatch.setattr(starviewd, "LOCKS", str(path))
  hub = make_hub(onroad=True, started=True)
  assert hub.control({"action": "locks"}) == {"ok": True, "doors": None, "live": True}
  doors = {"driver": "unlocked", "passenger": "locked", "slide_1": "locked", "slide_2": "locked", "back": None}
  path.write_text(json.dumps({"v": 3, "doors": doors, "time": 5.0}))
  r = hub.control({"action": "locks"})
  assert r["doors"] == doors and r["live"] and r["time"] == 5.0


def test_locks_go_to_starlock_only_when_they_change(monkeypatch):
  sent = []
  states = iter([{"doors": None, "live": True}] * 2 + [{"doors": {"driver": "locked"}, "live": True}] * 2 +
                [{"doors": {"driver": "locked"}, "live": False}])
  hub = SimpleNamespace(lock_state=lambda: next(states))
  from openpilot.starpilot.system.starview import ble_door
  monkeypatch.setattr(ble_door, "announce", sent.append)
  starviewd.locks_watch(hub, ble_door, period=0, rounds=5)
  assert [(m["d"]["dr"], m["live"]) for m in sent] == [("?", True), ("L", True), ("L", False)]


def test_offline_switch_and_download_door_actions(monkeypatch):
  from openpilot.starpilot.system.starview import offline
  calls = []
  state = {"on": False, "boot": False, "auto": True}
  monkeypatch.setattr(offline, "on", lambda: calls.append("on") or state.update(on=True))
  monkeypatch.setattr(offline, "off", lambda: calls.append("off") or state.update(on=False))
  monkeypatch.setattr(offline, "active", lambda: state["on"])
  monkeypatch.setattr(offline, "boot_installed", lambda: state["boot"])
  monkeypatch.setattr(offline, "install", lambda: calls.append("install") or state.update(boot=True))
  monkeypatch.setattr(offline, "door_status", lambda: {"open": False, "autoClose": state["auto"]})
  monkeypatch.setattr(offline, "set_auto_close", lambda v: calls.append(f"auto={v}") or state.update(auto=v))
  monkeypatch.setattr(offline, "door_close", lambda: calls.append("close"))
  monkeypatch.setattr(offline, "door_expire", lambda now=None: calls.append("expire"))
  hub = make_hub()
  assert hub.control({"action": "offline"}) == {"ok": True, "on": False, "boot": False, "door": {"open": False, "autoClose": True}}
  r = hub.control({"action": "offline", "on": True})
  assert r["ok"] and r["on"] and r["boot"] and calls == ["on", "install"]
  r = hub.control({"action": "offline_door", "autoClose": False})
  assert r == {"ok": True, "door": {"open": False, "autoClose": False}}
  hub.control({"action": "offline_door", "close": True})
  hub.control({"action": "offline_door", "autoClose": True})
  assert calls[2:] == ["auto=False", "close", "auto=True", "expire"]
  assert not hub.control({"action": "offline", "on": False})["on"]

  def broken():
    raise RuntimeError("ip -4 -batch: RTNETLINK answers: Operation not permitted")
  monkeypatch.setattr(offline, "on", broken)
  assert hub.control({"action": "offline", "on": True}) == {"ok": False, "error": "ip -4 -batch: RTNETLINK answers: Operation not permitted"}


def test_offline_tick_closes_a_held_door_and_restores_the_boot_service(monkeypatch):
  from openpilot.starpilot.system.starview import offline
  calls = []
  monkeypatch.setattr(offline, "door_expire", lambda now=None: calls.append("expire"))
  monkeypatch.setattr(offline, "enabled", lambda: True)
  monkeypatch.setattr(offline, "boot_installed", lambda: False)
  monkeypatch.setattr(offline, "install", lambda: calls.append("install"))
  monkeypatch.setattr(starviewd.Hub, "_offline_time", lambda self, now, started: None)
  hub = make_hub(started=True)
  hub.offline_tick(100.0)
  assert calls == ["expire"]                              # car on: no remount
  hub.offline_tick(110.0)
  assert calls == ["expire"]                              # every 30 s only
  hub.started = False
  hub.offline_tick(131.0)
  hub.offline_tick(170.0)
  assert calls == ["expire", "expire", "install", "expire"]   # installed once


def test_doorbelt_history_any_time_live_and_learn_only_parked(monkeypatch, tmp_path):
  from openpilot.starpilot.system.starview import doorbelt
  monkeypatch.setattr(doorbelt, "MAP", str(tmp_path / "bits.json"))
  monkeypatch.setattr(doorbelt, "EVENTS", str(tmp_path / "events.jsonl"))
  monkeypatch.setattr(doorbelt, "SCANNED", str(tmp_path / "scanned.json"))
  monkeypatch.setattr(doorbelt, "ROOT", str(tmp_path / "realdata"))
  hub = make_hub()
  r = hub.control({"action": "doorbelt"})
  assert r["ok"] and not r["carOn"] and r["drives"] == [] and r["pending"] == 0
  assert [i["id"] for i in r["items"]][:2] == ["door_driver", "door_passenger"]
  assert hub.control({"action": "doorbelt", "op": "live"}) == {"ok": False, "error": "Turn the car on (in Park) first."}
  assert hub.control({"action": "doorbelt", "op": "begin"})["ok"] is False
  hub.started = True
  monkeypatch.setattr(starviewd, "techstream_parked", lambda h: False)
  assert hub.control({"action": "doorbelt", "op": "live"}) == {"ok": False, "error": "Put it in Park and stand still."}
  assert hub.control({"action": "doorbelt", "op": "nope"})["ok"] is False


def test_offline_clock_runs_beside_the_heartbeat_and_only_sets_the_clock_with_the_car_off(monkeypatch):
  from openpilot.starpilot.system.starview import offline
  calls = []
  monkeypatch.setattr(offline, "door_expire", lambda now=None: None)
  monkeypatch.setattr(offline, "enabled", lambda: True)
  monkeypatch.setattr(offline, "boot_installed", lambda: True)
  monkeypatch.setattr(offline, "time_allow", lambda: calls.append("allow") or 3)
  monkeypatch.setattr(offline, "clock_fix", lambda: calls.append("clock") or 0.0)
  monkeypatch.setattr(offline, "update_allow", lambda: calls.append("agnos") or 0)
  threads = []
  monkeypatch.setattr(starviewd.threading, "Thread", lambda target, args, **kw: threads.append((target, args)) or SimpleNamespace(start=lambda: None))
  hub = make_hub(started=True)
  hub.offline_tick(100.0)
  hub.offline_tick(131.0)                      # still busy: no second thread
  assert len(threads) == 1
  target, args = threads.pop()
  target(*args)
  assert calls == ["allow", "agnos"] and hub._offline_time_next == 100.0 + 300   # car on: no clock, again in 5 min
  hub.started = False
  hub.offline_tick(400.0)
  target, args = threads.pop()
  target(*args)
  assert calls[2:] == ["allow", "agnos", "clock"] and hub._offline_time_next == 400.0 + hub.OFFLINE_TIME_S
  monkeypatch.setattr(offline, "time_allow", lambda: 0)     # no network yet
  monkeypatch.setattr(offline, "update_allow", lambda: 1 / 0)      # a failing lookup never moves the clock check
  hub.offline_tick(400.0 + hub.OFFLINE_TIME_S)
  target, args = threads.pop()
  target(*args)
  assert hub._offline_time_next == 400.0 + hub.OFFLINE_TIME_S + hub.OFFLINE_TIME_RETRY_S


@pytest.mark.parametrize("dumpsys,awake,expect,started", [
  ("  mFocusedApp=ActivityRecord{8d1c2a u0 com.starpilot.starview/.SettingsActivity t1234}\n", True, "nothing", False),
  ("  mFocusedApp=ActivityRecord{8d1c2a u0 com.starpilot.starview/.SettingsActivity t1234}\n", False, "woke", False),
  ("  mCurrentFocus=Window{a1 u0 com.starpilot.starview/com.starpilot.starview.MainActivity}\n  mFocusedApp=null\n", True, "nothing", False),
  ("  mFocusedApp=ActivityRecord{9 u0 com.google.android.apps.maps/com.google.Maps t7}\n", True, "started", True),
  ("  mCurrentFocus=Window{b2 u0 NotificationShade}\n  mFocusedApp=null\n", False, "started", True),
])
def test_car_on_never_restarts_starview_when_it_is_already_in_front(monkeypatch, dumpsys, awake, expect, started):
  calls = []

  def adb(*args, timeout=10):
    calls.append(args)
    return SimpleNamespace(stdout=dumpsys if args[:2] == ("shell", "dumpsys") else "", returncode=0)
  monkeypatch.setattr(starviewd, "_adb", adb)
  assert starviewd._tablet_wake(awake) == expect
  assert (("shell", "am", "start", "-n", "com.starpilot.starview/.MainActivity") in calls) == started
  assert (("shell", "input", "keyevent", "KEYCODE_WAKEUP") in calls) == (not awake)


def test_fob_screen_requests(tmp_path):
  from openpilot.starpilot.system.starview import fob
  hub = make_hub(started=True)
  assert hub.control({"action": "fob"}) == {"ok": False, "error": "the key fob listener isn't running"}
  hub.fob = fob.FobWatch(started=lambda: True, after_off=lambda: False, door=lambda cmd: {"ok": True},
                         lock_state=lambda: {"doors": {}}, window=lambda hold: {"ok": True}, parked=lambda: True,
                         dongle=lambda: False, config_path=str(tmp_path / "fob.json"),
                         events_path=str(tmp_path / "events.jsonl"), seen_path=str(tmp_path / "seen.json"))
  st = hub.control({"action": "fob"})
  assert st["ok"] and st["on"] is True and st["ids"] == [] and st["mode"] == "car"
  assert hub.control({"action": "fob", "op": "set", "on": False})["on"] is False
  assert hub.control({"action": "fob", "op": "learn"})["learning"] == 60
  assert hub.control({"action": "fob", "op": "forget", "id": "c8a4ab584"})["ids"] == []
  assert hub.control({"action": "fob", "op": "history"}) == {"ok": True, "events": []}
  assert hub.control({"action": "fob", "op": "nope"})["ok"] is False


def test_hub_power_screen_requests(tmp_path):
  from openpilot.starpilot.system.starview.hub_power import HubPower
  hub = make_hub(started=False)
  assert hub.control({"action": "hub_power"}) == {"ok": False, "error": "USB hub power isn't running"}
  assert hub.hub_powered() is True          # not running: never blocks the fob or auto-tether
  (tmp_path / "enable").write_text("1\n")
  hub.hubpower = HubPower(vbus=str(tmp_path / "enable"), cfg=str(tmp_path / "hub_power.json"), log=lambda m: None)
  st = hub.control({"action": "hub_power"})
  assert st["ok"] and st["on"] is True and st["delay_min"] == 5 and st["port"] == "on"
  st = hub.control({"action": "hub_power", "op": "set", "delay_min": 600})
  assert st["delay_min"] == 300
  st = hub.control({"action": "hub_power", "op": "set", "on": False, "delay_min": 1})
  assert st["on"] is False and st["delay_min"] == 1
  hub.hubpower.cut = True
  assert hub.hub_powered() is False


class _PowerParams:
  """Just enough Params for Parked Power: one JSON file per key."""
  def __init__(self, d):
    self.d = d

  def get_param_path(self, key):
    return str(self.d / key)

  def put(self, key, value, block=False):
    (self.d / key).write_bytes(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def test_power_management_carries_parked_power(tmp_path):
  from openpilot.starpilot.system.starview.hub_power import HubPower
  hub = make_hub(started=False)
  hub.params = _PowerParams(tmp_path)
  (tmp_path / "enable").write_text("1\n")
  hub.hubpower = HubPower(vbus=str(tmp_path / "enable"), cfg=str(tmp_path / "hub_power.json"), log=lambda m: None,
                          cutoff_tenths=hub.comma_cutoff_tenths)
  st = hub.control({"action": "hub_power"})
  c = st["comma"]
  assert c["enabled"] is False and c["applied_hours"] == 30 and c["applied_volts"] == 11.8 and c["editable"] is True
  assert hub.comma_cutoff_tenths() == 118 and st["hub_cutoff_v"] == 12.0
  st = hub.control({"action": "hub_power", "op": "comma_set", "enabled": True, "hours": 2, "volts": 12.1})
  assert st["ok"] is True
  c = st["comma"]
  assert c["enabled"] is True and c["hours"] == 2 and c["volts"] == 12.1 and c["applied_hours"] == 2
  assert json.loads((tmp_path / "OffroadPowerPreferences").read_text()) == {
    "cutoffTenths": 121, "delayHours": 2, "enabled": True, "version": 1}
  assert hub.comma_cutoff_tenths() == 121
  st = hub.control({"action": "hub_power", "op": "comma_set", "enabled": False})
  assert st["comma"]["enabled"] is False and st["comma"]["hours"] == 2 and st["comma"]["applied_volts"] == 11.8
  hub.started = True                        # driving: Galaxy's rule, parked only
  st = hub.control({"action": "hub_power", "op": "comma_set", "enabled": True})
  assert st["ok"] is False and "parked" in st["error"] and st["comma"]["editable"] is False


def test_log_copy_starts_right_after_going_offroad():
  """Patch 73: the copy starts 15 s after openpilot goes offroad (car off or forced offroad), not at the next 5-min
  check - the hub (and the stick on it) switches off 5 min after parking."""
  d = starviewd.ArchiveDue()
  assert not d.tick(0, True)               # driving
  assert not d.tick(10, False)             # just parked / forced offroad
  assert not d.tick(24, False)
  assert d.tick(25, False)                 # 15 s later
  d.ran(60)
  assert not d.tick(65, False)
  assert not d.tick(359, False)
  assert d.tick(360, False)                # again 5 min after the last run, while offroad
  d.ran(370)
  assert not d.tick(375, True)             # back on the road
  assert not d.tick(380, False)
  assert d.tick(395, False)                # the next stop starts at once again


def test_log_copy_after_starviewd_starts_offroad():
  d = starviewd.ArchiveDue()
  assert not d.tick(100, False)
  assert d.tick(115, False)


def test_aol_from_the_tablets_carcontrol(clock):
  """Dec 1: StarPilot 7 no longer writes starpilotCarState.alwaysOnLateralEnabled - the guard follows carControl's
  latActive (steering while disengaged = Always On Lateral)."""
  from openpilot.cereal import messaging as cm
  assert starviewd.GUARD_SERVICES == ("selfdriveState", "deviceState", "carControl")
  hub = make_hub(onroad=True, started=True)
  for lat, want in [(True, True), (False, False)]:
    m = cm.new_message("carControl")
    m.carControl.latActive = lat
    hub._guard("carControl", m.to_bytes(), clock[0])
    assert hub.aol_active is want and hub._aol_steering() is want and hub._aol_sock is None


def test_safe_mode_is_retired_with_upstreams():
  """Upstream clears it at every start and shows no switch for it any more: the tablet's old one stays grey."""
  from openpilot.starpilot import settings_retirement
  import inspect
  assert 'params.remove("SafeMode")' in inspect.getsource(settings_retirement.retire_settings)
  ops = object.__new__(starviewd.DeviceOps)
  ops.params = FakeParams()
  assert ops._locked("SafeMode") and not ops._locked("IsMetric")
