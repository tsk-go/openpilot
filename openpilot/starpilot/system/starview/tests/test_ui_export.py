"""Videos with the comma's screen for the tablet (patch 117): the pieces, the claim, the render side, a bookmark's
part of a drive through upstream's own ExportVideo, starviewd's action and the hooks."""
import ast
import base64
import dataclasses
import json
import os
import sys
import time
import types
from pathlib import Path

import pytest

from openpilot.starpilot.replay import export
from openpilot.starpilot.system.starview import ui_export
from openpilot.starpilot.system.starview.tests.test_starviewd_control import make_hub
from openpilot.starpilot.ui.onroad_customization import PROFILES, decode_document, default_document

REPO = Path(__file__).resolve().parents[5]
CLIENT = "a" * 32


def snapshot(values=None):
  return {"version": 1, "values": dict(values or {})}


def b64(raw: bytes) -> str:
  return base64.b64encode(raw).decode("ascii")


def unb64(text: str) -> bytes:
  return base64.b64decode(text)


# ------------------------------------------------------------------------------------------ the pieces
def test_every_widget_of_the_comma_fours_layout_and_the_extras():
  items = ui_export.pieces("compact")
  keys = [p["key"] for p in items]
  assert keys[:5] == ["path", "lane_lines", "markers", "alerts", "border"]
  assert keys[5:] == list(PROFILES["compact"]["widgets"])
  labels = {p["key"]: p["label"] for p in items}
  assert labels["max_speed"] == PROFILES["compact"]["widgets"]["max_speed"]["label"]
  # "on" is the comma's screen now: Galaxy's defaults here (the clock is off by default)
  on = {p["key"]: p["on"] for p in items}
  assert on["path"] and on["steering_wheel"] and not on["clock"]


def test_on_follows_the_comma_layout_and_the_side_camera_switch():
  doc = default_document()
  doc["layouts"]["compact"]["torque_bar"]["enabled"] = False
  on = {p["key"]: p["on"] for p in ui_export.pieces("compact", doc, pip_on=False)}
  assert not on["torque_bar"] and not on["pip_left"] and on["steering_wheel"]


# ------------------------------------------------------------------------------------------ the claim
def test_overlay_switches_off_only_the_unticked_widgets_and_stays_a_valid_document():
  doc = default_document()
  raw = json.dumps(doc).encode()
  snap = snapshot({"OnroadCustomizations": b64(raw), "IsMetric": b64(b"0")})
  out = ui_export.overlay(snap, "compact", {"steering_wheel", "torque_bar", "alerts"})
  new = decode_document(unb64(out["values"]["OnroadCustomizations"]))
  layout = new["layouts"]["compact"]
  assert not layout["steering_wheel"]["enabled"] and not layout["torque_bar"]["enabled"]
  assert layout["max_speed"]["enabled"] == doc["layouts"]["compact"]["max_speed"]["enabled"]
  assert new["layouts"]["large"] == doc["layouts"]["large"]      # the other screen size untouched
  assert out["values"]["IsMetric"] == snap["values"]["IsMetric"]
  assert "PIPPreviewEnabled" not in out["values"]


def test_overlay_without_a_saved_layout_starts_from_galaxys_default_and_turns_the_side_camera_off():
  out = ui_export.overlay(snapshot(), "compact", {"pip_left"})
  new = decode_document(unb64(out["values"]["OnroadCustomizations"]))
  assert not new["layouts"]["compact"]["pip_left"]["enabled"]
  assert unb64(out["values"]["PIPPreviewEnabled"]) == b"0"


def test_overlay_with_only_extras_leaves_the_display_alone():
  snap = snapshot({"IsMetric": b64(b"1")})
  assert ui_export.overlay(snap, "compact", {"path", "border"}) == snap


def session(tmp_path, values=None):
  d = tmp_path / "session"
  d.mkdir()
  (d / "display.json").write_text(json.dumps(snapshot(values)))
  return d


def test_a_tablet_export_claims_its_request(tmp_path):
  req = str(tmp_path / "req.json")
  d = session(tmp_path)
  ui_export.write_request(CLIENT, "compact", ["clock", "border", "nonsense"], [70.0, 85.0], req)
  assert ui_export.claim(d, {"purpose": "export"}, CLIENT, req)
  assert not os.path.exists(req)                                  # taken over once
  choice = json.loads((d / ui_export.CHOICE).read_text())
  assert choice == {"off": ["border", "clock"], "window": [70.0, 85.0]}
  values = json.loads((d / "display.json").read_text())["values"]
  assert not decode_document(unb64(values["OnroadCustomizations"]))["layouts"]["compact"]["clock"]["enabled"]
  assert oct((d / "display.json").stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("status,client,age", [({"purpose": "view"}, CLIENT, 0), ({"purpose": "export"}, "b" * 32, 0),
                                               ({"purpose": "export"}, CLIENT, 120), ({"purpose": "export"}, None, 0)])
def test_galaxys_exports_and_old_requests_are_left_alone(tmp_path, status, client, age):
  req = str(tmp_path / "req.json")
  d = session(tmp_path)
  before = (d / "display.json").read_text()
  ui_export.write_request(CLIENT, "compact", ["clock"], None, req)
  body = json.loads(Path(req).read_text())
  body["at"] = time.monotonic() - age
  Path(req).write_text(json.dumps(body))
  assert not ui_export.claim(d, status, client, req)
  assert (d / "display.json").read_text() == before
  assert not (d / ui_export.CHOICE).exists()


# ------------------------------------------------------------------------------------------ the Routes tab's arm
ROUTE = "000001c6--8409464079"


def arm_file(tmp_path, route=ROUTE, purpose="view", off=("clock", "path"), age=0.0):
  armed = str(tmp_path / "arm.json")
  ui_export.write_armed(route, purpose, "compact", list(off) + ["nonsense"], armed)
  if age:
    body = json.loads(Path(armed).read_text())
    body["at"] = time.monotonic() - age
    Path(armed).write_text(json.dumps(body))
  return armed


@pytest.mark.parametrize("purpose", ["view", "export"])
def test_the_routes_tab_lays_its_pieces_over_galaxys_next_session_of_that_drive(tmp_path, purpose):
  armed = arm_file(tmp_path, purpose=purpose)
  d = session(tmp_path)
  status = {"purpose": purpose, "target": "web", "routeId": ROUTE}
  assert ui_export.claim(d, status, "g" * 32, str(tmp_path / "none.json"), armed)    # Galaxy's own client id
  assert not os.path.exists(armed)                                                 # once
  assert json.loads((d / ui_export.CHOICE).read_text()) == {"off": ["clock", "path"], "window": None}
  values = json.loads((d / "display.json").read_text())["values"]
  assert not decode_document(unb64(values["OnroadCustomizations"]))["layouts"]["compact"]["clock"]["enabled"]
  d2 = tmp_path / "s2"
  d2.mkdir()
  (d2 / "display.json").write_text(json.dumps(snapshot()))
  assert not ui_export.claim(d2, status, "g" * 32, str(tmp_path / "none.json"), armed)   # the next one is Galaxy's own


@pytest.mark.parametrize("status,age", [({"purpose": "view", "target": "web", "routeId": "000001c7--1111111111"}, 0),
                                        ({"purpose": "export", "target": "web", "routeId": ROUTE}, 0),
                                        ({"purpose": "view", "target": "native", "routeId": ROUTE}, 0),
                                        ({"purpose": "view", "target": "web", "routeId": ROUTE}, 60),
                                        ({"purpose": "view", "target": "web"}, 0), ("nonsense", 0)])
def test_an_arm_is_only_for_its_drive_and_purpose_and_only_while_fresh(tmp_path, status, age):
  armed = arm_file(tmp_path, age=age)
  d = session(tmp_path)
  before = (d / "display.json").read_text()
  assert not ui_export.claim(d, status, None, str(tmp_path / "none.json"), armed)
  assert (d / "display.json").read_text() == before and not (d / ui_export.CHOICE).exists()


def test_a_starviewd_export_still_takes_its_own_request_before_an_arm(tmp_path):
  armed = arm_file(tmp_path, purpose="export", off=("path",))
  req = str(tmp_path / "req.json")
  ui_export.write_request(CLIENT, "compact", ["clock"], None, req)
  d = session(tmp_path)
  assert ui_export.claim(d, {"purpose": "export", "target": "web", "routeId": ROUTE}, CLIENT, req, armed)
  assert json.loads((d / ui_export.CHOICE).read_text())["off"] == ["clock"]
  assert not os.path.exists(req) and os.path.exists(armed)


def test_starviewd_arms_only_good_requests(tmp_path):
  ex = ui_export.Exports(owner=Owner(), prof="compact", request_path=str(tmp_path / "req.json"), root=tmp_path,
                         armed_path=str(tmp_path / "arm.json"))
  assert not ex.action({"op": "arm", "route": "../x", "purpose": "view"})["ok"]
  assert not ex.action({"op": "arm", "route": ROUTE, "purpose": "drive"})["ok"]
  assert "unknown pieces" in ex.action({"op": "arm", "route": ROUTE, "purpose": "view", "off": ["rocket"]})["error"]
  assert not (tmp_path / "arm.json").exists()
  assert ex.action({"op": "arm", "route": ROUTE, "purpose": "export", "off": ["alerts", "clock"]}) == {"ok": True}
  body = json.loads((tmp_path / "arm.json").read_text())
  assert body["route"] == ROUTE and body["purpose"] == "export" and body["off"] == ["alerts", "clock"]
  assert oct((tmp_path / "arm.json").stat().st_mode & 0o777) == "0o600"


# ------------------------------------------------------------------------------------------ the render side
class Renderer:
  def _draw_path(self, sm):
    return "path"

  def _draw_disengaged_path(self, available):
    return "standby path"

  def _draw_lane_lines(self):
    return "lanes"

  def _draw_blind_spot_lanes(self, **kw):
    return "bsm"

  def _draw_markers(self):
    return "lead"


@dataclasses.dataclass(frozen=True)
class Alert:
  size: int = 0
  text1: str = ""


@dataclasses.dataclass(frozen=True)
class State:
  alert: Alert = Alert()
  speed: float = 0.0


class View:
  def __init__(self):
    self.seen = []
    self.status_edge = types.SimpleNamespace(draw=lambda *a, **k: "border")

  def render(self, state):
    self.seen.append(state)


@pytest.fixture
def fake_state_module(monkeypatch):
  mod = types.ModuleType("openpilot.starpilot.ui.onroad_state")
  mod.OnroadAlert = Alert
  monkeypatch.setitem(sys.modules, "openpilot.starpilot.ui.onroad_state", mod)


def core():
  return types.SimpleNamespace(camera=types.SimpleNamespace(_model_renderer=Renderer()), view=View())


def choose(tmp_path, off, window=None):
  (tmp_path / ui_export.CHOICE).write_text(json.dumps({"off": off, "window": window}))


def test_apply_leaves_out_what_was_unticked(tmp_path, fake_state_module):
  choose(tmp_path, ["path", "lane_lines", "markers", "alerts", "border", "clock"])
  c = core()
  assert ui_export.apply(c, tmp_path) == {"path", "lane_lines", "markers", "alerts", "border"}
  r = c.camera._model_renderer
  assert r._draw_path(None) is None and r._draw_disengaged_path(True) is None
  assert r._draw_lane_lines() is None and r._draw_blind_spot_lanes(offset=(0, 0)) is None and r._draw_markers() is None
  assert c.view.status_edge.draw(1, 2) is None
  c.view.render(State(alert=Alert(size=2, text1="TAKE CONTROL"), speed=12.0))
  assert c.view.seen == [State(alert=Alert(), speed=12.0)]       # everything else of the state as it was


def test_apply_with_everything_ticked_or_no_choice_changes_nothing(tmp_path, fake_state_module):
  c = core()
  assert ui_export.apply(c, tmp_path) == set()                    # no choice: Galaxy's own export
  choose(tmp_path, ["clock"])
  assert ui_export.apply(c, tmp_path) == set()
  r = c.camera._model_renderer
  assert r._draw_path(None) == "path" and r._draw_lane_lines() == "lanes" and c.view.status_edge.draw() == "border"
  alert = State(alert=Alert(size=2))
  c.view.render(alert)
  assert c.view.seen == [alert]


STATUS = {"segmentRanges": [[0, 0.0, 59.95], [1, 60.05, 119.95], [3, 180.1, 240.0]], "start": 0.0, "end": 240.0}


def test_the_window_in_tablet_time_maps_onto_the_owners_coverage():
  assert ui_export.window_ranges([70, 85], STATUS) == [(pytest.approx(70.05), pytest.approx(85.05))]
  # across a segment boundary: the two pieces joined only where the coverage is continuous
  assert ui_export.window_ranges([50, 75], STATUS) == [(50.0, 59.95), (60.05, pytest.approx(75.05))]
  # across a missing segment: the gap left out
  assert ui_export.window_ranges([110, 200], STATUS) == [(pytest.approx(110.05), 119.95), (180.1, pytest.approx(200.1))]
  with pytest.raises(ValueError):
    ui_export.window_ranges([125, 175], STATUS)                   # no video there
  with pytest.raises(ValueError):
    ui_export.window_ranges([10, 5], STATUS)


class Mux:
  def __init__(self, w, h, packet):
    self.init = b"init"
    self.codec = "avc1"

  def frame(self, packet, *, pts_us, duration_us, keyframe):
    return b"f"

  def close(self):
    pass


class Engine:
  def __init__(self):
    self.sent = []

  def command(self, value, reprime=False):
    self.sent.append(value)
    return True


def test_a_bookmarks_part_is_exported_through_upstreams_own_exporter(tmp_path, monkeypatch):
  """The export starts paused at its segment's start and plays only once it has its first frame: without the lead-in
  seek a window starting later never gets one (upstream alone stays paused); with it the window is filmed."""
  monkeypatch.setattr(export, "MediaMux", Mux)
  monkeypatch.setattr(export, "disk_budget", lambda d: 1 << 30)
  choose(tmp_path, [], [70, 85])
  status = {**STATUS, "position": 60.05, "paused": True, "state": "paused", "end": 240.0}

  def run(lead):
    d = tmp_path / ("lead" if lead else "plain")
    d.mkdir()
    exporter = export.ExportVideo(d, 64, 32, export.export_ranges(status, 1), 1 << 30)
    assert exporter.ranges == [(60.05, 119.95)]
    assert ui_export.window(exporter, status, tmp_path)
    assert exporter.ranges == [(pytest.approx(70.05), pytest.approx(85.05))] and exporter.duration == pytest.approx(15.0)
    engine = Engine()
    s = dict(status)
    exporter.frame(b"k", position=s["position"], keyframe=True)   # the paused first frame at the segment's start
    for _ in range(5):
      if lead:
        ui_export.lead_in(exporter, engine, s, published_epoch=1)
      for cmd in engine.sent:
        if cmd["op"] == "seek":
          s["position"] = cmd["position"]
      engine.sent = [c for c in engine.sent if c["op"] != "seek"]
      exporter.frame(b"k", position=s["position"], keyframe=True)
      exporter.advance(engine, s, False)
    return exporter, engine, s

  plain, engine, _ = run(False)
  assert not plain.seen and not any(c["op"] == "pause" for c in engine.sent)   # stuck paused at the segment's start

  exporter, engine, s = run(True)
  assert exporter.seen and engine.sent[-1] == {"op": "pause", "paused": False, "requestId": engine.sent[-1]["requestId"]}
  s["paused"] = False
  t0, k = s["position"], 0
  done = False
  while not done:
    k += 1
    t = round(t0 + 0.05 * k, 3)    # the camera's 20 frames a second
    s["position"] = t
    exporter.frame(b"f", position=t, keyframe=False)
    if exporter.advance(engine, s, False):
      done = True
    elif engine.sent[-1]["op"] == "pause" and engine.sent[-1]["paused"]:
      s["paused"] = True
  assert exporter.elapsed == pytest.approx(15.0) and 290 <= exporter.frames <= 302
  exporter.close()


def test_lead_in_is_one_seek_and_only_for_a_window(tmp_path):
  e = types.SimpleNamespace(ranges=[(70.05, 85.05)], seen=False, index=0, sv_lead=False)
  engine = Engine()
  st = {"paused": True, "position": 60.05}
  assert not ui_export.lead_in(e, engine, st, published_epoch=0)  # before the first frame is out
  assert ui_export.lead_in(e, engine, st, published_epoch=1)
  assert not ui_export.lead_in(e, engine, st, published_epoch=1)
  assert [c["op"] for c in engine.sent] == ["seek"]
  plain = types.SimpleNamespace(ranges=[(60.05, 119.95)], seen=False, index=0)   # Galaxy's export: never
  assert not ui_export.lead_in(plain, engine, st, published_epoch=1)


# ------------------------------------------------------------------------------------------ starviewd's side
class Owner:
  def __init__(self):
    self.calls = []
    self.export = None

  def __call__(self, payload):
    self.calls.append(payload)
    op = payload["op"]
    if op == "status":
      s = {"ownerId": "o" * 32, "offroad": True, "owned": True, "purpose": "export", "sessionId": "s" * 32}
      if self.export is not None:
        s["export"] = {**self.export, "owned": payload["clientId"] == self.export["client"]}
      return {"ok": True, "result": s}
    if op == "export-start":
      self.export = {"id": "e" * 32, "routeId": payload["routeId"], "segment": payload.get("segment"),
                     "state": "rendering", "progress": 0.0, "bytes": 0, "filename": "x.mp4", "error": None,
                     "client": payload["clientId"]}
      return {"ok": True, "result": {}}
    if op == "stop":
      return {"ok": True, "result": {}}
    if op == "export-clear":
      return {"ok": True, "result": {"cleared": True}}
    return {"ok": False, "error": {"code": "invalid_request", "message": "invalid request"}}


def test_a_bookmark_export_asks_the_owner_for_its_segment_with_the_pieces(tmp_path):
  owner = Owner()
  ex = ui_export.Exports(owner=owner, prof="compact", request_path=str(tmp_path / "req.json"), root=tmp_path)
  r = ex.start({"route": "000001c6--8409464079", "window": [70, 85], "off": ["clock", "alerts"]})
  assert r["ok"] and r["export"]["state"] == "rendering"
  start = next(c for c in owner.calls if c["op"] == "export-start")
  assert start["segment"] == 1 and start["clientId"] == ex.client and start["expectedOwnerId"] == "o" * 32
  req = json.loads((tmp_path / "req.json").read_text())
  assert req["client"] == ex.client and req["off"] == ["alerts", "clock"] and req["window"] == [70.0, 85.0]
  owner.export.update(state="ready", bytes=1234)
  st = ex.status()
  assert st["export"]["path"] == str(tmp_path / "exports" / ("e" * 32) / "replay.mp4")


def test_another_clients_export_is_not_ours_and_bad_requests_are_refused(tmp_path):
  owner = Owner()
  owner.export = {"id": "e" * 32, "routeId": "r", "segment": 0, "state": "ready", "progress": 1, "bytes": 1,
                  "filename": "x.mp4", "error": None, "client": "c" * 32}
  ex = ui_export.Exports(owner=owner, prof="compact", request_path=str(tmp_path / "req.json"), root=tmp_path)
  assert ex.status()["export"] is None
  assert not ex.start({"route": "../x"})["ok"]
  assert not ex.start({"route": "r", "window": [10, 9999]})["ok"]
  assert "unknown pieces" in ex.start({"route": "r", "off": ["rocket"]})["error"]
  assert not any(c["op"] == "export-start" for c in owner.calls)
  assert not (tmp_path / "req.json").exists()


def test_starviewd_refuses_with_the_car_on_and_pauses_the_tablets_replay(monkeypatch):
  hub = make_hub(started=True)
  assert hub.control({"action": "ui_export", "op": "status"})["carOn"]
  hub = make_hub()
  paused = []
  hub.replay = types.SimpleNamespace(active=True, control=lambda op, value=0.0: paused.append(op))
  hub.ui_exports = types.SimpleNamespace(action=lambda req, adb=None: {"ok": True, "op": req["op"]})
  assert hub.control({"action": "ui_export", "op": "start", "route": "r"}) == {"ok": True, "op": "start"}
  assert paused == ["pause"]


def test_allow_record_sets_the_app_op_over_adb():
  calls = []
  ok = types.SimpleNamespace(returncode=0, stdout="", stderr="")
  assert ui_export.allow_record(lambda *a: calls.append(a) or ok) == {"ok": True, "error": None}
  assert calls == [("shell", "appops", "set", "com.starpilot.starview", "PROJECT_MEDIA", "allow")]
  assert not ui_export.allow_record(lambda *a: None)["ok"]


def test_the_tablets_replay_knows_when_its_drive_began(tmp_path):
  from openpilot.starpilot.system.starview import replay
  t0 = 1_797_528_000.0
  for i in (2, 3):
    d = tmp_path / f"r--{i}"
    d.mkdir()
    f = d / "rlog.zst"
    f.write_bytes(b"x")
    os.utime(f, (t0 + 60 * (i - 2) + 60, t0 + 60 * (i - 2) + 60))
  # segment 2 ended at t0 + 60, so it began at t0 and drive time 0 (segment 0's start) was two minutes earlier
  assert replay.wall_zero({2: tmp_path / "r--2", 3: tmp_path / "r--3"}) == t0 - 120
  assert replay.wall_zero({}) is None


# ------------------------------------------------------------------------------------------ the hooks
def function(path, name, cls=None):
  tree = ast.parse(path.read_text())
  for node in ast.walk(tree):
    if isinstance(node, ast.ClassDef) and (cls is None or node.name == cls):
      for item in node.body:
        if isinstance(item, ast.FunctionDef) and item.name == name:
          return item
    if cls is None and isinstance(node, ast.FunctionDef) and node.name == name:
      return node
  raise AssertionError(f"{name} not found")


def calls_in(node):
  return [ast.unparse(n) for n in ast.walk(node) if isinstance(n, ast.Call)]


def test_hooks_in_place():
  replay_dir = REPO / "openpilot/starpilot/replay"
  owner_src = (replay_dir / "owner.py").read_text()
  assert "from openpilot.starpilot.system.starview import ui_export  # fork" in owner_src
  run = function(replay_dir / "owner.py", "_run", "ReplayOwner")
  src = ast.unparse(run)
  assert src.index("self._display_snapshot(directory)") < src.index("ui_export.claim(directory, self.status, self.export_client)")
  assert src.index("ui_export.claim(") < src.index("self.spawn(")              # before the worker reads display.json

  render_path = replay_dir / "render.py"
  assert "from openpilot.starpilot.system.starview import ui_export  # fork" in render_path.read_text()
  new_view = function(render_path, "_new_view", "Compositor")
  assert ast.unparse(new_view.body[-1]) == "ui_export.apply(self)"           # after the view and its layers are made
  loop = ast.unparse(function(render_path, "run"))
  assert loop.index("exporter = ExportVideo(") < loop.index("ui_export.window(exporter, status)")
  assert (loop.index("ui_export.lead_in(exporter, engine, status, published_epoch)") <
          loop.index("exporter.advance(engine, status, core.readback.pending)"))
