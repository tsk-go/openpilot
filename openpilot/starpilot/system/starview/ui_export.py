"""A drive's video with the comma's screen on it, made for the tablet, with only the pieces the owner ticked (patch 117,
Dec 18; owner: "In Galaxy in routes you have the option to download segments with UI, I want to have the same option on
the tablet but 1 you can select device UI or tablet UI 2 you can select what part of the UI u want to export every
single icon should be able to add or remove").

Galaxy's own exporter makes it (Routes > a drive > Replay with UI > Export segment / route: the replay owner,
openpilot/starpilot/replay/owner.py, plays the drive back at normal speed and draws the comma's screen over the road
camera into an MP4; parked only). This file adds three things to it, for the tablet's exports only:
  * the pieces: every widget of the comma's onroad layout for its screen size (OnroadCustomizations, the list Galaxy's
    layout page edits) plus the path, the lane lines, the lead car and stop markers, alerts and the border, each on
    or off for that one export. The comma's own layout is never changed: the export plays from a copy of the display
    settings (the session's display.json), and the copy is what changes.
  * a part of a drive: StarView's "From a bookmark" (90 s before it to 15 s after) is a window inside a segment or
    across two, where Galaxy exports a whole segment or the whole drive.
  * the tablet asking: starviewd action `ui_export` {op: pieces | start | status | cancel | clear | allow_record}.

How a tablet export finds its way: starviewd writes REQUEST (its own client id, the pieces, the window) and asks the
owner for an export with that client id. The owner, as it writes the session's display.json (`claim`, one hook line in
owner._run), finds the request with the same client id, writes the session's choice (CHOICE in the session folder) and
lays the layout's on / off over display.json's copy of OnroadCustomizations (and the cabin camera's PIPPreviewEnabled).
The render worker (render.py) then reads CHOICE for what the layout can't say: `apply` (one hook line at the end of
Compositor._new_view, so it holds for every new camera and view after a seek) stops the path / lanes / markers from
being drawn, blanks alerts and leaves the border out; `window` (one line after ExportVideo is made) replaces the
segment's range with the window; `lead_in` (one line in the loop) seeks to the window's start once the first frame
is out (the export starts paused at its segment's start and only plays once it rendered its first frame - a window
starting later would never get one). Galaxy's own exports never match a request, so they are untouched.

The tablet's Routes tab (StarView 3.0.0, Dec 22; owner: "the same layout as in Galaxy so I can preview and to be able to
select what I want from the UI"): Galaxy's own Routes page, shown on the tablet, plays and exports through Galaxy as
anywhere else, so its sessions carry Galaxy's client ids (replay_http.actor), which nothing here can know. The tablet
says beforehand what the next one is for: starviewd action `ui_export` {op: arm, route, purpose: view | export, off}
writes ARMED, and `claim` lays it over the next Galaxy-web session of that drive and purpose started within ARM_FRESH_S
(once; a session it doesn't match - another drive, a native replay, a stale arm - is left as Galaxy made it). Changing a
piece during a preview is a new arm and a new start (the tablet restarts the preview where it was).

Times: the tablet counts a drive like its own replay does (segment n starts at n x 60 s); `window` maps that onto the
owner's per-segment coverage (status segmentRanges: [segment, begin, end]). Standard library only (the render-side
functions import upstream's UI modules lazily)."""
import base64
import dataclasses
import json
import math
import os
import time
import uuid
from pathlib import Path

REQUEST = "/dev/shm/starview_ui_export.json"
ARMED = "/dev/shm/starview_ui_arm.json"     # the tablet's Routes tab: the next Galaxy session's pieces
ARM_FRESH_S = 30.0                        # an arm older than this is never claimed
PURPOSES = ("view", "export")
CHOICE = "starview_export.json"           # in the replay session's folder
FRESH_S = 60.0                            # a request older than this is never claimed
SEGMENT_S = 60.0
MAX_WINDOW_S = 600.0                      # a window is a short clip (a bookmark's is 105 s)
# what the layout can't switch off: drawn by the camera / model layer and the onroad view
EXTRAS = (("path", "Path"), ("lane_lines", "Lane lines and road edges"), ("markers", "Lead car and stop markers"),
          ("alerts", "Alerts"), ("border", "Border"))
CABIN = "pip_left"                        # the comma four's side camera widget ("Adj Spot Camera")


# ------------------------------------------------------------------------------------------ the comma's pieces
def profile() -> str:
  """The replay owner's screen size (owner.main): the comma four ("mici") draws the compact UI, the others the large."""
  from openpilot.common.hardware import HARDWARE
  return "compact" if HARDWARE.get_device_type() == "mici" else "large"


def pieces(prof: str, document: dict | None = None, pip_on: bool | None = None) -> list[dict]:
  """Every piece the export can leave out, in Galaxy's order: [{key, label, group, on}] - on = on the comma's screen now."""
  from openpilot.starpilot.ui.onroad_customization import PROFILES, default_document
  doc = document if document is not None else default_document()
  layout = doc.get("layouts", {}).get(prof, {})
  out = [{"key": k, "label": label, "group": "Road", "on": True} for k, label in EXTRAS]
  for key, widget in PROFILES[prof]["widgets"].items():
    on = bool(layout.get(key, {}).get("enabled", widget["default"].get("enabled", True)))
    if key == CABIN and pip_on is not None:
      on = on and pip_on
    out.append({"key": key, "label": str(widget.get("label") or key), "group": "Screen", "on": on})
  return out


def current_pieces(params=None) -> dict:
  from openpilot.starpilot.ui.onroad_customization import read_customization
  if params is None:
    from openpilot.common.params import Params
    params = Params()
  prof = profile()
  try:
    pip_on = bool(params.get_bool("PIPPreviewEnabled"))
  except Exception:
    pip_on = None
  return {"ok": True, "profile": prof, "pieces": pieces(prof, read_customization(params), pip_on)}


def _keys(prof: str) -> set[str]:
  from openpilot.starpilot.ui.onroad_customization import PROFILES
  return {k for k, _ in EXTRAS} | set(PROFILES[prof]["widgets"])


# ------------------------------------------------------------------------------------------ owner side (claim)
def write_request(client: str, prof: str, off, window, path: str = REQUEST) -> None:
  keys = _keys(prof)
  off = sorted({str(k) for k in off or ()} & keys)
  body = {"client": client, "profile": prof, "off": off, "window": window, "at": time.monotonic()}
  tmp = path + ".tmp"
  with open(tmp, "w") as f:
    json.dump(body, f)
  os.chmod(tmp, 0o600)
  os.replace(tmp, path)


def _read_request(client, path: str = REQUEST) -> dict | None:
  try:
    with open(path) as f:
      req = json.load(f)
  except (OSError, ValueError):
    return None
  if (not isinstance(req, dict) or req.get("client") != client or not isinstance(req.get("off"), list) or
      not isinstance(req.get("at"), (int, float)) or not 0 <= time.monotonic() - req["at"] <= FRESH_S):
    return None
  return req


def write_armed(route: str, purpose: str, prof: str, off, path: str = ARMED) -> None:
  """The tablet's Routes tab: the pieces for the next Galaxy session of `route` (purpose view = its preview, export)."""
  keys = _keys(prof)
  off = sorted({str(k) for k in off or ()} & keys)
  body = {"route": route, "purpose": purpose, "profile": prof, "off": off, "window": None, "at": time.monotonic()}
  tmp = path + ".tmp"
  with open(tmp, "w") as f:
    json.dump(body, f)
  os.chmod(tmp, 0o600)
  os.replace(tmp, path)


def _read_armed(status: dict, path: str = ARMED) -> dict | None:
  """An arm for this session: a Galaxy web session (preview or export) of the same drive, armed within ARM_FRESH_S."""
  if status.get("target") != "web" or status.get("purpose") not in PURPOSES or not status.get("routeId"):
    return None
  try:
    with open(path) as f:
      req = json.load(f)
  except (OSError, ValueError):
    return None
  if (not isinstance(req, dict) or req.get("route") != status["routeId"] or req.get("purpose") != status["purpose"] or
      not isinstance(req.get("off"), list) or not isinstance(req.get("at"), (int, float)) or
      not 0 <= time.monotonic() - req["at"] <= ARM_FRESH_S):
    return None
  return req


def overlay(snapshot: dict, prof: str, off: set[str]) -> dict:
  """display.json's values with the layout's widgets in `off` switched off (OnroadCustomizations, the comma's own
  document or Galaxy's default when it has none) and the cabin camera off when it is. Nothing else changes."""
  from openpilot.starpilot.ui.onroad_customization import PROFILES, decode_document, default_document
  values = dict(snapshot.get("values", {}))
  widgets = off & set(PROFILES[prof]["widgets"])
  if widgets:
    raw = values.get("OnroadCustomizations")
    try:
      doc = decode_document(base64.b64decode(raw)) if raw else default_document()
    except (ValueError, TypeError, UnicodeError, RecursionError):
      doc = default_document()
    for key in widgets:
      doc["layouts"][prof][key]["enabled"] = False
    text = json.dumps(doc, separators=(",", ":")).encode()
    decode_document(text)    # still a document the comma reads, or nothing changes
    values["OnroadCustomizations"] = base64.b64encode(text).decode("ascii")
  if CABIN in off:
    values["PIPPreviewEnabled"] = base64.b64encode(b"0").decode("ascii")
  return {**snapshot, "values": values}


def claim(directory, status: dict, export_client, path: str = REQUEST, armed: str = ARMED) -> bool:
  """owner._run, right after its display snapshot: a tablet export takes its request over, or the tablet's Routes tab
  its arm (a Galaxy session of the drive it armed). True when it did."""
  if not isinstance(status, dict):
    return False
  req, used = None, None
  if status.get("purpose") == "export" and export_client:
    req, used = _read_request(export_client, path), path
  if req is None:
    req, used = _read_armed(status, armed), armed
  if req is None:
    return False
  try:
    os.unlink(used)
  except OSError:
    pass
  directory = Path(directory)
  prof = str(req.get("profile") or "")
  off = set(req["off"])
  try:
    display = directory / "display.json"
    snapshot = json.loads(display.read_bytes())
    changed = overlay(snapshot, prof, off)
    if changed != snapshot:
      tmp = directory / "display.starview"
      tmp.write_bytes(json.dumps(changed).encode())
      tmp.chmod(0o600)
      tmp.replace(display)
  except (OSError, ValueError, KeyError, TypeError):
    pass    # the layout as it is; the extras below still apply
  choice = {"off": sorted(off), "window": req.get("window")}
  out = directory / CHOICE
  out.write_text(json.dumps(choice))
  out.chmod(0o600)
  return True


# ------------------------------------------------------------------------------------------ render side
def _choice(root=None) -> dict | None:
  if root is None:
    params_root = os.environ.get("PARAMS_ROOT")
    if not params_root or os.environ.get("SP_REPLAY_CONTEXT") != "1":
      return None
    root = Path(params_root).parent
  try:
    value = json.loads((Path(root) / CHOICE).read_text())
  except (OSError, ValueError):
    return None
  return value if isinstance(value, dict) and isinstance(value.get("off"), list) else None


def _nothing(*_args, **_kwargs):
  return None


def apply(core, root=None) -> set[str]:
  """Compositor._new_view (after every new camera and view): the extras switched off. Returns what it switched off."""
  choice = _choice(root)
  if choice is None:
    return set()
  off = {str(k) for k in choice["off"]} & {k for k, _ in EXTRAS}
  renderer = getattr(getattr(core, "camera", None), "_model_renderer", None)
  if renderer is not None:
    if "path" in off:
      renderer._draw_path = _nothing
      renderer._draw_disengaged_path = _nothing
    if "lane_lines" in off:
      renderer._draw_lane_lines = _nothing
      renderer._draw_blind_spot_lanes = _nothing
    if "markers" in off:
      renderer._draw_markers = _nothing
  view = getattr(core, "view", None)
  if view is not None:
    if "border" in off and getattr(view, "status_edge", None) is not None:
      view.status_edge.draw = _nothing
    if "alerts" in off:
      from openpilot.starpilot.ui.onroad_state import OnroadAlert
      draw = view.render

      def render(state, _draw=draw):
        return _draw(dataclasses.replace(state, alert=OnroadAlert()))
      view.render = render
  return off


def coverage(status: dict) -> list[tuple[int, float, float]]:
  rows = status.get("segmentRanges") or []
  return [(int(r[0]), float(r[1]), float(r[2])) for r in rows
          if isinstance(r, list) and len(r) == 3 and all(isinstance(v, (int, float)) for v in r)]


def owner_position(t: float, rows) -> float | None:
  """The tablet's drive time (segment n starts at n x 60 s) as the owner's position, or None outside the video."""
  n = int(math.floor(t / SEGMENT_S))
  for seg, begin, end in rows:
    if seg == n:
      return min(end, max(begin, begin + (t - n * SEGMENT_S)))
  return None


def window_ranges(window, status: dict) -> list[tuple[float, float]]:
  """The window [from, to] (tablet drive time) as owner ranges, cut to the recorded coverage (gaps left out)."""
  rows = coverage(status)
  if not isinstance(window, (list, tuple)) or len(window) != 2 or not rows:
    raise ValueError("Invalid export window")
  t0, t1 = float(window[0]), float(window[1])
  if not (math.isfinite(t0) and math.isfinite(t1)) or t1 <= t0 or t1 - t0 > MAX_WINDOW_S:
    raise ValueError("Invalid export window")
  out = []
  for seg, begin, end in rows:
    lo = max(t0, seg * SEGMENT_S)
    hi = min(t1, seg * SEGMENT_S + (end - begin))
    if hi - lo < 0.2:
      continue
    a, b = owner_position(lo, rows), owner_position(hi, rows)
    if a is None or b is None or b - a < 0.2:
      continue
    if out and abs(out[-1][1] - a) < 1e-6:
      out[-1] = (out[-1][0], b)
    else:
      out.append((a, b))
  if not out:
    raise ValueError("This part of the drive has no recorded video")
  return out


def window(exporter, status: dict, root=None) -> bool:
  """render.run, right after ExportVideo is made: a tablet window replaces the segment's range."""
  choice = _choice(root)
  if exporter is None or choice is None or not choice.get("window"):
    return False
  ranges = window_ranges(choice["window"], status)
  exporter.ranges = ranges
  exporter.duration = sum(b - a for a, b in ranges)
  exporter.sv_lead = False
  return True


def lead_in(exporter, engine, status, published_epoch) -> bool:
  """render.run's loop: a window that starts after the export's first frame is reached by one seek. True when sent."""
  if (exporter is None or getattr(exporter, "sv_lead", True) or exporter.seen or not published_epoch or
      not status or not status.get("paused") or exporter.index != 0):
    return False
  begin = exporter.ranges[0][0]
  if status.get("position", begin) >= begin - 0.05:
    exporter.sv_lead = True
    return False
  engine.command({"op": "seek", "position": begin, "requestId": uuid.uuid4().hex})
  exporter.sv_lead = True
  return True


# ------------------------------------------------------------------------------------------ starviewd side
def _replay_root() -> Path:
  from openpilot.starpilot.replay.client import replay_root
  return replay_root()


def _owner(payload: dict) -> dict:
  from openpilot.starpilot.replay.client import request_operation
  return request_operation(payload, timeout=4)


class Exports:
  """starviewd's side: one client id for its exports, the owner asked through its local socket."""

  def __init__(self, owner=None, prof=None, request_path: str = REQUEST, root=None, armed_path: str = ARMED):
    self.client = uuid.uuid4().hex
    self.owner = owner or _owner
    self._profile = prof
    self.request_path = request_path
    self.armed_path = armed_path
    self._root = root

  @property
  def prof(self) -> str:
    if self._profile is None:
      self._profile = profile()
    return self._profile

  def _ask(self, payload: dict) -> dict:
    r = self.owner(payload)
    if not r.get("ok"):
      err = r.get("error") or {}
      raise RuntimeError(str(err.get("message") or err.get("code") or "replay refused"))
    return r["result"]

  def status(self) -> dict:
    s = self._ask({"op": "status", "clientId": self.client})
    exp = s.get("export")
    if not isinstance(exp, dict) or not exp.get("owned"):
      return {"ok": True, "export": None, "offroad": bool(s.get("offroad"))}
    out = {k: exp.get(k) for k in ("id", "routeId", "segment", "state", "progress", "bytes", "filename", "error")}
    if out["state"] == "ready" and isinstance(out["id"], str):
      root = Path(self._root) if self._root is not None else _replay_root()
      out["path"] = str(root / "exports" / out["id"] / "replay.mp4")
    return {"ok": True, "export": out, "offroad": bool(s.get("offroad"))}

  def start(self, req: dict) -> dict:
    route = str(req.get("route") or "")
    if not route or "/" in route or ".." in route:
      return {"ok": False, "error": "bad drive name"}
    seg = req.get("segment")
    win = req.get("window")
    if win is not None:
      if not (isinstance(win, list) and len(win) == 2 and all(isinstance(v, (int, float)) for v in win) and
              0 <= win[0] < win[1] and win[1] - win[0] <= MAX_WINDOW_S):
        return {"ok": False, "error": "bad part of the drive"}
      seg = int(win[0] // SEGMENT_S)
    if seg is not None and (not isinstance(seg, int) or isinstance(seg, bool) or not 0 <= seg <= 999999):
      return {"ok": False, "error": "bad segment"}
    off = req.get("off") or []
    if not isinstance(off, list) or not all(isinstance(k, str) for k in off):
      return {"ok": False, "error": "bad pieces"}
    unknown = set(off) - _keys(self.prof)
    if unknown:
      return {"ok": False, "error": "unknown pieces: " + ", ".join(sorted(unknown))}
    owner_id = self._ask({"op": "status", "clientId": self.client}).get("ownerId")
    write_request(self.client, self.prof, off, [float(win[0]), float(win[1])] if win else None, self.request_path)
    payload = {"op": "export-start", "routeId": route, "clientId": self.client, "requestId": uuid.uuid4().hex,
               "expectedOwnerId": owner_id}
    if seg is not None:
      payload["segment"] = seg
    try:
      self._ask(payload)
    except Exception:
      try:
        os.unlink(self.request_path)
      except OSError:
        pass
      raise
    return self.status()

  def arm(self, req: dict) -> dict:
    """The tablet's Routes tab, right before Galaxy's page starts a preview or an export of `route`."""
    route = str(req.get("route") or "")
    if not route or "/" in route or ".." in route or len(route) > 64:
      return {"ok": False, "error": "bad drive name"}
    purpose = req.get("purpose")
    if purpose not in PURPOSES:
      return {"ok": False, "error": "bad purpose"}
    off = req.get("off") or []
    if not isinstance(off, list) or not all(isinstance(k, str) for k in off):
      return {"ok": False, "error": "bad pieces"}
    unknown = set(off) - _keys(self.prof)
    if unknown:
      return {"ok": False, "error": "unknown pieces: " + ", ".join(sorted(unknown))}
    write_armed(route, purpose, self.prof, off, self.armed_path)
    return {"ok": True}

  def cancel(self) -> dict:
    s = self._ask({"op": "status", "clientId": self.client})
    if s.get("owned") and s.get("purpose") == "export" and s.get("sessionId"):
      self._ask({"op": "stop", "sessionId": s["sessionId"], "clientId": self.client, "requestId": uuid.uuid4().hex})
    return self.status()

  def clear(self, route: str) -> dict:
    self._ask({"op": "export-clear", "routeId": str(route)})
    return {"ok": True}

  def action(self, req: dict, adb=None) -> dict:
    op = req.get("op", "status")
    try:
      if op == "pieces":
        return current_pieces()
      if op == "start":
        return self.start(req)
      if op == "arm":
        return self.arm(req)
      if op == "status":
        return self.status()
      if op == "cancel":
        return self.cancel()
      if op == "clear":
        return self.clear(req.get("route", ""))
      if op == "allow_record":
        return allow_record(adb)
    except Exception as e:
      return {"ok": False, "error": str(e)[:200]}
    return {"ok": False, "error": f"unknown op {op}"}


PACKAGE = "com.starpilot.starview"


def allow_record(adb) -> dict:
  """The tablet's own screen recording without Android asking each time: StarView may project its screen (the
  PROJECT_MEDIA app op, set over the comma's adb link like the battery saver's settings)."""
  if adb is None:
    return {"ok": False, "error": "no adb"}
  r = adb("shell", "appops", "set", PACKAGE, "PROJECT_MEDIA", "allow")
  if r is None:
    return {"ok": False, "error": "the tablet isn't on the comma's USB link"}
  return {"ok": r.returncode == 0, "error": (r.stderr or r.stdout or "").strip()[:200] if r.returncode else None}
