#!/usr/bin/env python3
"""
starviewd -- StarView bridge daemon (Step 2).

Republishes cereal messages and the livestream H.264 camera feed over WebSocket to a tablet
on the USB tether (or any network), so the tablet can render a full native UI while the comma
does nothing but copy bytes.

Endpoints (default port 8090, env STARVIEW_PORT):
  GET  /                 test page: message/bytes counters per service + live video via WebCodecs
  GET  /status           JSON: clients, per-service rates, daemon CPU%
  WS   /data             text hello (JSON) then binary frames:  u8 name_len | name | raw capnp log.Event
                         client may send text JSON: {"subscribe": {"carState": 20, "modelV2": 0}}  (Hz, 0 = native)
                                                    {"ping": <any>}  -> {"pong": <any>, "t_ns": <device monotonic ns>}
  WS   /term             bash in a pty, persistent per ?sid=
  GET  /hello?n=<nonce>  pairing step 1: proof that this comma holds the tablet's pairing key (see pairing.py)
  POST /auth             pairing step 2: the tablet's proof -> a session pass for every other endpoint
  GET  /nav/tile/{style}/{z}/{x}/{y}.png
                         map tiles for the tablet's navigation map (nav_link.py); the route, its traffic and steps come
                         with the control actions "nav_state", "nav_set", "nav_cancel", "nav_route", "nav_options"
  HTTP /fs/*             file browser API for the tablet's Files screen (same guard) -- see the files section
  GET  /techstream/     TechStream, Toyota diagnostics (techstream/, from toyopilot); its API is /api/toyota/*
  Drive replay (replay.py): control actions "replay_list", "replay_start" {route, at}, "replay_control" {op, value};
                         while it plays, the tablet gets a recorded drive instead of the live data (parked only), and
                         the params push carries its state as "r".
  WS   /video/{road|wide|driver}
                         binary frames: 28-byte header | H.264 Annex-B (SPS/PPS prepended on keyframes)
                         header  = struct '<IQQIHH': frameId, timestampEof(ns mono), unixTimestampNanos, flags(bit0=key), width, height
                         The first frame a client receives is always a keyframe.

Design notes:
  * Zero cost when idle: msgq sockets are only created once a client asks for a service, and the reader
    thread sleeps while there are no clients at all.
  * Data path is copy-only: bytes from msgq -> WebSocket. No capnp parsing (except video, to split header/data).
  * Per-client, per-service rate limiting so a 100 Hz service can be delivered at 20 Hz to the UI.
  * Sets the IsLiveStreaming param while a video client is connected so manager starts stream_encoderd
    (process_config's stream_encoderd predicate must allow it while in a car -- see install_starview.py).
"""
import asyncio
import fcntl
import pty
import re
import signal
import termios
import json
import math
import os
import secrets
import struct
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

from aiohttp import web

from openpilot.cereal import messaging
from openpilot.cereal.services import SERVICE_LIST
from openpilot.common.params import Params, ParamKeyType
from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.system.starview import border_cues, compat, confidence, doorbelt, encoder_restart, live_hold, offline as offline_mode, pairing, replay
from openpilot.starpilot.system.starview import bookmark_logs, comma_pair, torque_scale, ui_export
from openpilot.starpilot.system.starview.hub_power import HubPower, STALE_S as HUB_STALE_S
from openpilot.starpilot.system.starview.tether import TetherWatch

try:
  from openpilot.common.version import get_build_metadata
except Exception:  # pragma: no cover
  get_build_metadata = None

PORT = int(os.getenv("STARVIEW_PORT", "8090"))
HOST = os.getenv("STARVIEW_HOST", "0.0.0.0")

# service -> default max rate (Hz) delivered to a client. 0 = native rate.
DEFAULT_RATES = {
  "carState": 20, "controlsState": 20, "selfdriveState": 20, "modelV2": 0, "radarState": 0,
  "longitudinalPlan": 10, "deviceState": 0, "driverMonitoringState": 10, "liveCalibration": 0,
  "navInstruction": 0, "carControl": 10, "pandaStates": 2, "liveTorqueParameters": 0,
  "starpilotPlan": 0, "starpilotSelfdriveState": 20, "starpilotCarState": 20, "starpilotDeviceState": 0,
  "starpilotOnroadEvents": 0, "starpilotLateralState": 20,
}
DEFAULT_RATES = {k: v for k, v in DEFAULT_RATES.items() if compat.known(k)}

# ---- params the tablet UI needs (read every second, pushed to /data clients as {"type":"params"}) ----
UI_PARAMS_PERSISTENT = [
  "IsMetric", "CameraView", "ModelUI", "AccelerationPath", "RainbowPath", "DynamicPathWidth",
  "PathColor", "LaneLinesColor", "PathEdgesColor", "HideLeadMarker", "LeadInfo", "RadarTracksUI",
  "LeadDetectionThreshold", "AdjacentLeadsUI", "AdjacentPath", "AdjacentPathMetrics", "BlindSpotPath",
  "LaneDetectionWidth", "ShowStoppingPoint", "ShowStoppingPointMetrics", "PedalsOnUI", "StaticPedalsOnUI",
  "DynamicPedalsOnUI", "ShowBrakeStatus", "OnroadDistanceButton", "HideSteeringWheel", "RotatingWheel",
  "ExperimentalMode", "ExperimentalModeConfirmed", "SafeMode", "ConditionalExperimental", "PersistExperimentalState",
  "ShowSpeedLimits", "UseVienna", "ShowSLCOffset", "SpeedLimitSources", "SLCAbbreviatedSources", "SLCActiveSourcesOnly",
  "RoadNameUI", "NavigationUI", "NavDestination", "NavLanePositioningAllowed", "NavDesiresAllowed", "EnableTorqueBarWidget", "ShowSteering", "SignalMetrics",
  "BlindSpotMetrics", "ShowCSCStatus", "BorderWidth", "StoppedTimer", "QOLVisuals", "Compass", "AlwaysOnDM",
  "DeveloperUI", "DeveloperMetrics", "DeveloperSidebar", "LongitudinalPersonality", "DriverCamera",
  "GalaxyDeviceName", "DongleId", "ForceOnroad", "ForceOffroad",
  "PathWidth", "LaneLinesWidth", "RoadEdgesWidth", "PathEdgeWidth", "LastGPSPosition",
  # settings panels (Toggles / Device / Developer / Software / Network) -- mirrors selfdrive/ui/layouts/settings/*.py
  "OpenpilotEnabledToggle", "DisengageOnAccelerator", "IsLdwEnabled", "IsRHD", "IsRHDOverride", "IsRhdDetected",
  "RecordFront", "RecordAudio", "AdbEnabled", "SshEnabled", "JoystickDebugMode", "AlphaLongitudinalEnabled",
  "ShowDebugInfo", "GithubUsername", "GsmRoaming", "GsmMetered", "GsmApn", "AutomaticUpdates", "HardwareSerial",
  "UpdaterCurrentDescription", "UpdaterNewDescription", "UpdaterState", "UpdaterTargetBranch", "UpdaterAvailableBranches",
  "UpdateAvailable", "UpdaterFetchAvailable", "UpdateFailedCount", "LastUpdateTime", "GitBranch", "IsTestedBranch", "PrimeType",
  "UsbGpuCompiled", "UsbGpuActive", "UsbGpuLoading",
  # offroad home (selfdrive/ui/layouts/home.py): version/model header, drive stats, offroad alerts
  "DrivingModelName", "Model", "ApiCache_DriveStats", "StarPilotStats",
  "Offroad_TemperatureTooHigh", "Offroad_ConnectivityNeededPrompt", "Offroad_ConnectivityNeeded", "Offroad_UpdateFailed",
  "Offroad_ChestnutNotDetected", "Offroad_ChestnutOverheated", "Offroad_ChestnutPcieUnavailable", "Offroad_ChestnutUncompiled",
  "Offroad_ChestnutUpdateFailed", "Offroad_ChestnutUsbSlow", "Offroad_IsTakingSnapshot", "Offroad_NeosUpdate",
  "Offroad_UnregisteredHardware", "Offroad_CarUnrecognized", "Offroad_NoFirmware", "Offroad_Recalibration",
  "Offroad_DriverMonitoringUncertain", "Offroad_ExcessiveActuation",
  # Big UI's side views from the cabin camera (pip_preferences.py): the tablet draws the same bubbles
  "PIPPreviewEnabled", "PIPPreviewMask", "PIPPreviewShowOnBlinker", "PIPPreviewShowOnBSM", "PIPPreviewInvert",
]
UI_PARAMS_MEMORY = ["CEStatus", "NavInstructionState", "NavInstructionCollapsed", "VisionSpeedLimit",
                    "SpeedLimitAccepted", "OnroadDistanceButtonPressed", "SwitchbackModeEnabled"]

# what a tablet may WRITE. persistent keys: display toggles + the few the BigUI buttons touch.
CONTROL_WRITE_PERSISTENT = {
  "ExperimentalMode", "SpeedLimitSources", "ModelUI", "AccelerationPath", "RainbowPath", "DynamicPathWidth",
  "HideLeadMarker", "LeadInfo", "RadarTracksUI", "AdjacentPath", "AdjacentPathMetrics", "BlindSpotPath",
  "ShowStoppingPoint", "PedalsOnUI", "OnroadDistanceButton", "HideSteeringWheel", "RotatingWheel",
  "ShowSpeedLimits", "ShowSLCOffset", "RoadNameUI", "NavigationUI", "EnableTorqueBarWidget", "ShowSteering",
  "SignalMetrics", "BlindSpotMetrics", "ShowCSCStatus", "StoppedTimer", "Compass", "CameraView",
  # Toggles panel
  "OpenpilotEnabledToggle", "SafeMode", "DisengageOnAccelerator", "IsLdwEnabled", "AlwaysOnDM", "IsRHD",
  "RecordFront", "RecordAudio", "IsMetric", "LongitudinalPersonality", "ExperimentalModeConfirmed",
  # Developer panel
  "AdbEnabled", "SshEnabled", "JoystickDebugMode", "AlphaLongitudinalEnabled", "ShowDebugInfo",
  # Software / Network
  "AutomaticUpdates", "UpdaterTargetBranch", "GsmRoaming", "GsmMetered", "GsmApn",
}
# Big UI's speed-limit buttons (projection_slc_action.py DEFAULT_SOCKET / SlcActionKind), sent like the car screen's
SLC_ACTION_SOCKET = "/tmp/starpilot-projection-slc.sock"
SLC_ACTION_KINDS = ("accept", "reject", "adopt")
CONTROL_WRITE_MEMORY = {"OnroadDistanceButtonPressed", "SpeedLimitAccepted", "NavInstructionCollapsed"}
# toggles that restart openpilot when changed while the car is on (toggles.py needs_restart / developer.py)
RESTART_PARAMS = {"OpenpilotEnabledToggle", "SafeMode", "RecordFront", "RecordAudio", "AlphaLongitudinalEnabled"}
# toggles the on-device UI only allows offroad
OFFROAD_ONLY_PARAMS = {"AdbEnabled", "JoystickDebugMode"}


# ------------------------------------------------------------------------------------------ device ops
# Everything the on-device settings panels can do that Galaxy can't: nmcli Wi-Fi/tethering, Galaxy pairing,
# GitHub SSH keys, calibration resets, reboot/power-off, updater.  All run in the executor (blocking OK).
def _run(cmd, timeout=30, sudo_retry=True):
  r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
  if r.returncode != 0 and sudo_retry and ("privilege" in r.stderr.lower() or "not authorized" in r.stderr.lower()
                                            or "permission denied" in r.stderr.lower()):
    r = subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True, timeout=timeout)
  return r


def put_typed(p, key, val):
  """Params.put is strictly typed per key -- coerce whatever JSON gave us to the key's declared type."""
  try:
    t = p.get_type(key)
  except Exception:
    t = None
  if t == ParamKeyType.BOOL:
    p.put(key, val.strip().lower() in ("1", "true", "yes", "on") if isinstance(val, str) else bool(val))
  elif t == ParamKeyType.INT:
    p.put(key, int(float(val)))
  elif t == ParamKeyType.FLOAT:
    p.put(key, float(val))
  elif t == ParamKeyType.JSON:
    p.put(key, val if isinstance(val, (dict, list)) else json.loads(val))
  elif t == ParamKeyType.STRING:
    p.put(key, str(val))
  else:
    p.put(key, val if isinstance(val, (bool, int, float, str)) else str(val))


def nmcli(*args, timeout=30):
  return _run(["nmcli", *args], timeout=timeout)


def _nm_split(line, nfields):
  """split an `nmcli -t` line into nfields, honouring the backslash escapes nmcli uses for ':'"""
  out, cur, i = [], [], 0
  while i < len(line):
    ch = line[i]
    if ch == "\\" and i + 1 < len(line):
      cur.append(line[i + 1])
      i += 2
      continue
    if ch == ":" and len(out) < nfields - 1:
      out.append("".join(cur))
      cur = []
      i += 1
      continue
    cur.append(ch)
    i += 1
  out.append("".join(cur))
  while len(out) < nfields:
    out.append("")
  return out


# the tablet's Software page after a fast update stopped at untracked files it would overwrite (upstream Dec 6
# "Allow confirmed updates to back up conflicting untracked files": Galaxy offers "Update anyway")
UPDATE_ANYWAY_TEXT = "The update would overwrite files that aren't part of openpilot. Tap Update again to back them up and continue."


class DeviceOps:
  def __init__(self, params, params_mem):
    self.params = params
    self.params_mem = params_mem
    self.galaxy_dir = Path("/data/galaxy")
    self._tether_ssid = None
    self._wifi_dev = None

  # ---- helpers ----
  def dongle_id(self):
    try:
      return self.params.get("DongleId") or ""
    except Exception:
      return ""

  def tether_ssid(self):
    if self._tether_ssid is None:
      d = self.dongle_id()
      self._tether_ssid = "weedle" + (("-" + d[:4]) if d else "")
    return self._tether_ssid

  def wifi_dev(self):
    if self._wifi_dev is None:
      r = nmcli("-t", "-f", "DEVICE,TYPE", "dev", "status", timeout=10)
      for line in r.stdout.splitlines():
        dev, typ = _nm_split(line, 2)
        if typ == "wifi":
          self._wifi_dev = dev
          break
      if self._wifi_dev is None:
        self._wifi_dev = "wlan0"
    return self._wifi_dev

  def car_params(self):
    try:
      from opendbc.car.structs import car
      b = self.params.get("CarParams")
      return messaging.log_from_bytes(b, car.CarParams) if b else None
    except Exception:
      return None

  # ---- info block (pushed with the params snapshot) ----
  def info(self):
    out = {}
    try:
      out["has_ssh_keys"] = bool(self.params.get("GithubSshKeys"))
    except Exception:
      out["has_ssh_keys"] = False
    out["galaxy_paired"] = self._galaxy_paired()
    out["galaxy_url"] = self._galaxy_url()
    try:
      pt = int(self.params.get("PrimeType") or -2)
    except Exception:
      pt = -2
    out["comma_paired"] = pt > -1
    CP = self.car_params()
    if CP is not None:
      lat_only = False  # 7.0 has no lateral-only experimental mode
      has_long = self.params.get_bool("AlphaLongitudinalEnabled") if CP.alphaLongitudinalAvailable else CP.openpilotLongitudinalControl
      out["alpha_long_available"] = bool(CP.alphaLongitudinalAvailable)
      out["has_longitudinal_control"] = bool(has_long)
      out["experimental_available"] = bool(has_long or lat_only)
      out["car"] = CP.carFingerprint
    else:
      out["alpha_long_available"] = False
      out["has_longitudinal_control"] = False
      out["experimental_available"] = False
    out["calib"] = self._calib_text()
    out["lock"] = [k for k in ("OpenpilotEnabledToggle", "ExperimentalMode", "SafeMode", "DisengageOnAccelerator", "IsLdwEnabled",
                               "AlwaysOnDM", "IsRHD", "RecordFront", "RecordAudio", "IsMetric") if self._locked(k)]
    return out

  def _locked(self, k):
    try:
      return bool(self.params.get_bool(k + "Lock"))
    except Exception:
      return False

  def _calib_text(self):
    """same text device.py builds for the Reset Calibration description"""
    from openpilot.cereal import log
    from openpilot.starpilot.schema_cache import get_cache
    parts = []
    try:
      b = get_cache(self.params, "CalibrationParams")
      if b:
        calib = messaging.log_from_bytes(b, log.Event).extrinsicsCalibration
        if calib.calStatus != log.ExtrinsicsCalibration.Status.uncalibrated:
          pitch = math.degrees(calib.rpyCalib[1])
          yaw = math.degrees(calib.rpyCalib[2])
          parts.append(f"Your device is pointed {abs(pitch):.1f}° {'down' if pitch > 0 else 'up'} and {abs(yaw):.1f}° {'left' if yaw > 0 else 'right'}.")
    except Exception:
      pass
    try:
      b = get_cache(self.params, "LiveDelay")
      lag = messaging.log_from_bytes(b, log.Event).lateralDelay.calPerc if b else 0
      parts.append(f"Steering lag calibration is {lag}% complete." if lag < 100 else "Steering lag calibration is complete.")
    except Exception:
      pass
    try:
      b = get_cache(self.params, "LiveTorqueParameters")
      if b:
        t = messaging.log_from_bytes(b, log.Event).lateralTorqueParameters
        if t.useParams:
          parts.append(f"Steering torque response calibration is {t.calPerc}% complete." if t.calPerc < 100
                       else "Steering torque response calibration is complete.")
    except Exception:
      pass
    return " ".join(parts)

  # ---- Galaxy pairing: through the local Galaxy's own API (galaxy_local.py), like the comma's settings screen
  def _galaxy_status(self):
    now = time.monotonic()
    if now - getattr(self, "_gx_t", -1e9) > 30.0:
      from openpilot.starpilot.system.starview import galaxy_local
      self._gx, self._gx_t = galaxy_local.remote("status"), now
    return self._gx

  def _galaxy_paired(self):
    return bool(self._galaxy_status()["paired"])

  def _galaxy_url(self):
    return self._galaxy_status()["url"]

  def _galaxy_op(self, action, password=""):
    from openpilot.starpilot.system.starview import galaxy_local
    st = galaxy_local.remote(action, password)
    self._gx, self._gx_t = st, time.monotonic()
    return {"ok": st["ok"], "url": st["url"], "error": st["error"]} if not st["ok"] else {"ok": True, "url": st["url"]}

  def galaxy_pair(self, password):
    return self._galaxy_op("pair", password)

  def galaxy_unpair(self):
    return self._galaxy_op("unpair")

  def comma_pair_url(self):
    from openpilot.common.api import Api
    d = self.dongle_id()
    if not d:
      return {"ok": False, "error": "no DongleId"}
    token = Api(d).get_token({"pair": True})
    return {"ok": True, "url": f"https://connect.comma.ai/?pair={token}"}

  # ---- SSH keys (widgets/ssh_key.py) ----
  def ssh_add(self, username):
    import requests
    username = (username or "").strip()
    if not username:
      return {"ok": False, "error": "empty username"}
    try:
      r = requests.get(f"https://github.com/{username}.keys", timeout=15)
      r.raise_for_status()
      keys = r.text.strip()
      if not keys:
        raise ValueError("no keys")
    except requests.exceptions.Timeout:
      return {"ok": False, "error": "Request timed out"}
    except Exception:
      return {"ok": False, "error": f"No SSH keys found for user '{username}'"}
    self.params.put("GithubUsername", username)
    self.params.put("GithubSshKeys", keys)
    return {"ok": True, "username": username, "keys": len(keys.splitlines())}

  def ssh_remove(self):
    self.params.remove("GithubUsername")
    self.params.remove("GithubSshKeys")
    return {"ok": True}

  # ---- Wi-Fi / tethering (system/ui/widgets/network.py via nmcli) ----
  def wifi_status(self):
    dev = self.wifi_dev()
    ssid, state = "", ""
    r = nmcli("-t", "-f", "DEVICE,STATE,CONNECTION", "dev", "status", timeout=10)
    for line in r.stdout.splitlines():
      d, st, con = _nm_split(line, 3)
      if d == dev:
        state, ssid = st, con
    ip = ""
    r = nmcli("-t", "-g", "IP4.ADDRESS", "dev", "show", dev, timeout=10)
    if r.stdout.strip():
      ip = r.stdout.strip().split("|")[0].split("/")[0]
    metered = "unknown"
    if ssid:
      r = nmcli("-t", "-g", "connection.metered", "con", "show", "id", ssid, timeout=10)
      metered = r.stdout.strip() or "unknown"
    teth = self.tether_ssid()
    return {"ok": True, "ssid": ssid if ssid != teth else "", "state": state, "ip": ip, "tethering": ssid == teth,
            "tether_ssid": teth, "metered": metered, "connecting": state.startswith("connecting")}

  def wifi_scan(self, rescan=False):
    saved = set()
    r = nmcli("-t", "-f", "NAME,TYPE", "con", "show", timeout=10)
    for line in r.stdout.splitlines():
      name, typ = _nm_split(line, 2)
      if typ == "802-11-wireless":
        saved.add(name)
    args = ["-t", "-f", "IN-USE,SIGNAL,SECURITY,SSID", "dev", "wifi", "list", "--rescan", "yes" if rescan else "auto"]
    r = nmcli(*args, timeout=25)
    nets = {}
    for line in r.stdout.splitlines():
      inuse, sig, sec, ssid = _nm_split(line, 4)
      if not ssid or ssid == self.tether_ssid():
        continue
      try:
        sig = int(sig)
      except ValueError:
        sig = 0
      n = nets.get(ssid)
      if n is None or sig > n["strength"]:
        nets[ssid] = {"ssid": ssid, "strength": sig, "secured": bool(sec.strip()), "security": sec.strip(),
                      "connected": inuse.strip() == "*" or (n["connected"] if n else False), "saved": ssid in saved}
      elif inuse.strip() == "*":
        n["connected"] = True
    lst = sorted(nets.values(), key=lambda x: (not x["connected"], -x["strength"]))
    st = self.wifi_status()
    return {"ok": True, "networks": lst, **{k: v for k, v in st.items() if k != "ok"}}

  def wifi_connect(self, ssid, password="", hidden=False):
    if not ssid:
      return {"ok": False, "error": "no ssid"}
    dev = self.wifi_dev()
    if not password:
      # saved profile (or open network)
      r = nmcli("con", "up", "id", ssid, timeout=45)
      if r.returncode == 0:
        return {"ok": True, "ssid": ssid}
      if "Secrets were required" in r.stderr or "no secrets" in r.stderr.lower() or "802-11-wireless-security" in r.stderr:
        return {"ok": False, "need_auth": True, "ssid": ssid, "error": "password required"}
      if "unknown connection" not in r.stderr.lower() and "not found" not in r.stderr.lower() and "no connection" not in r.stderr.lower():
        pass  # fall through and try a fresh connect (e.g. open network with no saved profile)
    if password:
      nmcli("con", "delete", "id", ssid, timeout=10)  # replace a stale profile instead of creating "<ssid> 1"
    args = ["dev", "wifi", "connect", ssid, "ifname", dev]
    if password:
      args += ["password", password]
    if hidden:
      args += ["hidden", "yes"]
    r = nmcli(*args, timeout=60)
    if r.returncode != 0:
      err = (r.stderr or r.stdout).strip()
      need = "Secrets were required" in err or "password" in err.lower() or "802-11-wireless-security" in err
      # nmcli leaves a broken profile behind on a wrong password -- drop it so the next try is clean
      if need:
        nmcli("con", "delete", "id", ssid, timeout=10)
      return {"ok": False, "need_auth": need, "ssid": ssid, "error": err[:300]}
    return {"ok": True, "ssid": ssid}

  def wifi_forget(self, ssid):
    r = nmcli("con", "delete", "id", ssid, timeout=15)
    return {"ok": r.returncode == 0, "ssid": ssid, "error": r.stderr.strip()[:200]}

  def wifi_metered(self, mode):  # "unknown" | "yes" | "no"
    st = self.wifi_status()
    if not st["ssid"]:
      return {"ok": False, "error": "not connected to Wi-Fi"}
    r = nmcli("con", "modify", "id", st["ssid"], "connection.metered", mode, timeout=15)
    return {"ok": r.returncode == 0, "error": r.stderr.strip()[:200]}

  def _ensure_tether_profile(self):
    r = nmcli("-t", "-f", "NAME", "con", "show", timeout=10)
    if self.tether_ssid() in [l.strip() for l in r.stdout.splitlines()]:
      return
    nmcli("con", "add", "type", "wifi", "ifname", self.wifi_dev(), "con-name", self.tether_ssid(), "autoconnect", "no",
          "ssid", self.tether_ssid(), "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg",
          "ipv4.method", "shared", "ipv4.addresses", "192.168.43.1/24", "ipv4.gateway", "192.168.43.1",
          "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", "swagswagcomma", timeout=20)

  def tether(self, on):
    self._ensure_tether_profile()
    if on:
      r = nmcli("con", "up", "id", self.tether_ssid(), timeout=45)
      if r.returncode == 0:
        try:
          from openpilot.system.ui.lib.tethering_nat import ensure_tethering_nat
          ensure_tethering_nat()
        except Exception as e:
          cloudlog.warning(f"starview: tethering NAT: {e}")
    else:
      r = nmcli("con", "down", "id", self.tether_ssid(), timeout=30)
    return {"ok": r.returncode == 0, "tethering": on, "error": r.stderr.strip()[:200]}

  def tether_password(self, password=None):
    self._ensure_tether_profile()
    if password is None:
      r = nmcli("-s", "-t", "-g", "802-11-wireless-security.psk", "con", "show", "id", self.tether_ssid(), timeout=10)
      return {"ok": True, "password": r.stdout.strip(), "ssid": self.tether_ssid()}
    if len(password) < 8:
      return {"ok": False, "error": "password must be at least 8 characters"}
    r = nmcli("con", "modify", "id", self.tether_ssid(), "wifi-sec.psk", password, timeout=15)
    if r.returncode == 0 and self.wifi_status()["tethering"]:
      nmcli("con", "up", "id", self.tether_ssid(), timeout=45)
    return {"ok": r.returncode == 0, "error": r.stderr.strip()[:200]}

  def gsm_apply(self):
    """push GsmRoaming/GsmApn/GsmMetered params into the 'lte' profile (temporary, like WifiManager.update_gsm_settings)"""
    roaming = self.params.get_bool("GsmRoaming")
    apn = (self.params.get("GsmApn") or "").strip()
    metered = self.params.get_bool("GsmMetered")
    args = ["con", "modify", "--temporary", "id", "lte", "gsm.home-only", "no" if roaming else "yes",
            "gsm.apn", apn, "gsm.auto-config", "yes" if apn == "" else "no", "connection.metered", "unknown" if metered else "no"]
    r = nmcli(*args, timeout=15)
    if r.returncode == 0:
      nmcli("con", "up", "id", "lte", timeout=30)
    return {"ok": r.returncode == 0, "error": r.stderr.strip()[:200]}

  # ---- updater (software.py) ----
  def _updater(self, action):
    from openpilot.starpilot.galaxy.software_operations import UpdaterProcess, SoftwareOperationError
    with self._sw_lock:
      if getattr(self, "_upd", None) is None:
        self._upd = UpdaterProcess()        # kept: one managerState reader for good, like Galaxy's
    deadline = time.monotonic() + 2.0     # managerState comes at 2 Hz; a new reader waits for the next one
    while True:
      try:
        return self._upd.send(action)
      except SoftwareOperationError:
        if time.monotonic() > deadline:
          raise
        time.sleep(0.25)

  # 7.0's fast update (Galaxy's Software › Update): the tablet's Software page used Dom's Galaxy /api/update/fast,
  # which 7.0's Galaxy no longer has. Same owner and checks as Galaxy's /api/software/action, sharing the updater link.
  _sw_lock = threading.Lock()

  def _software(self):
    from openpilot.starpilot.galaxy.software_operations import SoftwareOperations, UpdaterProcess
    with self._sw_lock:
      if getattr(self, "_sw", None) is None:
        if getattr(self, "_upd", None) is None:
          self._upd = UpdaterProcess()
        self._sw = SoftwareOperations(process=self._upd)
      return self._sw

  def software_status(self):
    try:
      sw = self._software()
      st = sw.status.snapshot()
      ops = sw.snapshot(include_history=False)
    except Exception as e:
      return {"ok": False, "error": str(e) or "Software status is unavailable"}
    keep = ("progress", "parked", "canFastUpdate", "canCheck", "reason", "request", "updaterAvailable", "canUpdateAnyway")
    out = {k: ops.get(k) for k in keep}
    if out.get("canUpdateAnyway") and isinstance(out.get("request"), dict):
      # Galaxy shows "Update anyway" here (Dec 7); the tablet's page shows this error with its Update button, which
      # then means the same (software_fast)
      out["request"] = dict(out["request"], error=UPDATE_ANYWAY_TEXT)
    return {"ok": True, "installed": st["installed"], "updater": st["updater"], "operations": out}

  def software_fast(self):
    from openpilot.starpilot.galaxy.software_operations import SoftwareOperationError
    try:
      sw = self._software()
      branch = sw.status.snapshot()["installed"]["branch"]
      ops = sw.snapshot(include_history=False)
      req = ops.get("request") or {}
      # "update" like Galaxy's Update button: fast when it can be, else the full update (this fork's commits change files
      # outside the fast-update allowlist, which "fast" alone refuses: "Native build inputs or artifacts changed ...").
      # After the fast update stopped at untracked files it would overwrite: Galaxy's "Update anyway" (back them up)
      action = "update-anyway" if ops.get("canUpdateAnyway") and req.get("target") == branch else "update"
      sw.action(action, {"action": action, "branch": branch}, authorized=lambda: True)
    except SoftwareOperationError as e:
      return {"ok": False, "error": str(e.args[0]) if e.args else "Update refused"}
    except Exception as e:
      return {"ok": False, "error": str(e) or "Software status is unavailable"}
    return {"ok": True, "branch": branch}

  def update_check(self):
    try:
      self._updater("check")
    except Exception as e:
      return {"ok": False, "error": str(e)}
    return {"ok": True}

  def update_download(self):
    try:
      self._updater("download")
    except Exception as e:
      return {"ok": False, "error": str(e)}
    return {"ok": True}

  def error_log(self):
    try:
      return {"ok": True, "text": Path("/data/error_logs/error.txt").read_text(encoding="utf-8", errors="replace")[-20000:]}
    except Exception:
      return {"ok": True, "text": "No error log found."}

LIVE_HOLD_S = 600.0   # livestream encoder stays on this long after the last video client leaves
VIDEO_CAMS = {"road": "livestreamNarrowRoadEncodeData", "wide": "livestreamWideRoadEncodeData", "driver": "livestreamCabinEncodeData"}
V4L2_BUF_FLAG_KEYFRAME = 0x8
VIDEO_HDR = struct.Struct("<IQQIHH")
DATA_QUEUE = 256      # frames per data client before dropping
VIDEO_QUEUE = 8       # frames per video client before resync-on-keyframe
TICK_S = 0.010        # reader thread period (adds <= 10 ms latency)


def drive_state_request(params, mode: str) -> dict:
  """Galaxy's Force drive state, 7.0 style: one request record owned by the manager (starpilot/drive_state)."""
  try:
    from openpilot.starpilot.drive_state.owner import DriveStateOwner
    from openpilot.starpilot.storage import starpilot_storage_root
    owner = DriveStateOwner(params, starpilot_storage_root() / "drive-state")
    cur = owner.snapshot()
    if not cur.available:
      return {"ok": False, "error": "openpilot is not running."}
    # override_allowed as the comma's own settings screen (DriveStateControl): the engaged / Always On Lateral checks
    # are starviewd's (control "drive_state")
    st = owner.request(mode, expected_revision=cur.revision, authorized=lambda: True, override_allowed=lambda: True)
    return {"ok": True, "mode": st.mode.value}
  except Exception as e:
    return {"ok": False, "error": str(e)}


class PicoBlinker:
  """Turn signals from the tablet's blinker buttons, through the Pico relay box (same protocol as starpilot/tools/blink.py):
  one character every 0.2 s while a side is held - 'L' / 'R' latched (TL/TR + CR) - and '0' to release. The tablet sends
  the side it holds every 250 ms; if that stops for 0.6 s (button let go, link lost, app closed) the signal is released
  here, and the Pico itself drops everything after 1 s without a character. Both sides at once is never sent: the Pico
  switches both off when asked for both (a real stalk can't close both sides), and the tablet asks for "off" then.

  Why the tablet signals (its automatic blinker) goes to SIGNAL_PATH while the side is held, for desire_helper:
  "turn left|right" = a route turn (never start a lane change from it), "lane left|right" = a lane change the driver
  confirmed on the tablet (tap or steering nudge) or set to automatic (counts as the nudge), then time.monotonic().
  Rewritten with every request (4x a second) and removed on release; desire_helper ignores it once it is 1 s old.

  Relay 3 is StarLock's window close ('W'): wired across the driver's door key switch (lock side), so holding it is
  holding the key turned to lock - with the car off the Sienna closes every window and the sunroof (its own anti-pinch),
  and locks the doors. Held only while StarLock keeps asking (WINDOW_KEEP_S); the Pico never closes two relays at once."""
  KEEP_S = 0.6
  WINDOW_KEEP_S = 1.2          # StarLock's hold-to-close: a slow Bluetooth answer shouldn't let go of the "key"
  PERIOD_S = 0.2
  SIGNAL_PATH = "/dev/shm/starview_signal"
  WHYS = ("turn", "lane", "exit")

  def __init__(self, path=None, signal_path=None):
    self.path = path
    self.signal_path = signal_path or self.SIGNAL_PATH
    self.fd = None
    self.side = "0"
    self.why = ""
    self.until = 0.0
    self.lock = threading.Lock()
    self.thread = None

  def _signal(self, side: str, why: str) -> None:
    """Publish (or clear, why "") why this side is held, stamped with the time."""
    try:
      if not why or side not in ("left", "right"):
        if self.why:
          self.why = ""
          os.remove(self.signal_path)
        return
      tmp = self.signal_path + ".tmp"
      with open(tmp, "w") as f:
        f.write(f"{why} {side} {time.monotonic():.3f}")
      os.replace(tmp, self.signal_path)
      self.why = f"{why} {side}"
    except FileNotFoundError:
      self.why = ""
    except OSError as e:
      cloudlog.warning(f"starview: blinker signal file: {e}")

  def _port(self):
    if self.path:
      return self.path
    import glob
    # only a Pico (Raspberry Pi USB vendor 2e8a): never write L/R/0 into some other serial device on the comma
    cands = sorted(glob.glob('/dev/serial/by-id/*MicroPython*')) + [t for t in sorted(glob.glob('/dev/ttyACM*')) if self._is_pico(t)]
    if not cands:
      raise RuntimeError("Pico relay box not found (no /dev/ttyACM*) - is it plugged into the comma?")
    return cands[0]

  @staticmethod
  def _is_pico(tty):
    try:
      dev = os.path.realpath(f"/sys/class/tty/{os.path.basename(tty)}/device")
      return Path(dev).parent.joinpath("idVendor").read_text().strip().lower() == "2e8a"
    except OSError:
      return False

  def _open(self):
    if self.fd is None:
      port = self._port()
      from openpilot.starpilot.system.starview import devperm
      devperm.grant(port)   # AGNOS 20.5.2 brings it up root-only (devperm.py)
      fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
      a = termios.tcgetattr(fd)
      a[0] = a[1] = a[3] = 0
      a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
      termios.tcsetattr(fd, termios.TCSANOW, a)
      self.fd = fd
    if self.thread is None:
      self.thread = threading.Thread(target=self._run, name="starview-blinker", daemon=True)
      self.thread.start()

  def _write(self, ch):
    if self.fd is None:                       # port dropped by an earlier failed write
      return
    try:
      os.write(self.fd, ch.encode())
    except OSError as e:                      # unplugged / stalled: drop the port, the Pico releases on its own
      cloudlog.warning(f"starview: blinker write: {e}")
      try:
        os.close(self.fd)
      except OSError:
        pass
      self.fd = None
      self.side = "0"
      self._signal("off", "")

  def window(self, hold: bool) -> dict:
    """StarLock's hold-to-close: relay 3 ('W') while asked every 250 ms, released WINDOW_KEEP_S after the last ask."""
    with self.lock:
      if not hold:
        if self.side == "W":
          for _ in range(3):
            self._write("0")
          self.side = "0"
        return {"ok": True, "held": False}
      if self.side in ("L", "R"):
        return {"ok": False, "error": "a turn signal is on"}
      self._open()
      if self.side != "W":
        self._write("W")
      self.side = "W" if self.fd is not None else "0"
      self.until = time.monotonic() + self.WINDOW_KEEP_S
      return {"ok": self.side == "W", "held": self.side == "W", **({} if self.side == "W" else {"error": "relay box lost"})}

  def set(self, side: str, why: str = "") -> dict:
    ch = {"left": "L", "right": "R"}.get(side, "0")
    why = why if why in self.WHYS else ""
    with self.lock:
      if ch == "0" and self.side == "W":      # the tablet letting go of a blinker never lets go of StarLock's window
        return {"ok": True, "side": "off", "signal": True}
      if ch == "0" and self.fd is None:       # nothing open, nothing held: no need to find the Pico to let go
        self.side = "0"
        self._signal("off", "")
        return {"ok": True, "side": "off", "signal": True, "whys": list(self.WHYS)}
      self._open()
      if ch == "0":
        if self.side != "0":
          for _ in range(3):
            self._write("0")
        self.side = "0"
        self._signal("off", "")
      else:
        if ch != self.side:
          self._write(ch)
        self.side = ch if self.fd is not None else "0"
        self.until = time.monotonic() + self.KEEP_S
        self._signal(side if self.side != "0" else "off", why)
    # "signal": this starviewd tells desire_helper why it signals (the tablet's automatic blinker needs that); "whys":
    # which reasons it passes on (patch 80: "exit" - a signal only, for the route's exit from our lane)
    return {"ok": True, "side": side if ch != "0" else "off", "signal": True, "whys": list(self.WHYS)}

  def _run(self):
    while True:
      time.sleep(self.PERIOD_S)
      with self.lock:
        if self.fd is None or self.side == "0":
          continue
        if time.monotonic() > self.until:     # the tablet stopped asking: let go
          for _ in range(3):
            self._write("0")
          self.side = "0"
          self._signal("off", "")
        else:
          self._write(self.side)


class DataClient:
  def __init__(self, ws, loop):
    self.ws = ws
    self.loop = loop
    self.q: asyncio.Queue = asyncio.Queue(maxsize=DATA_QUEUE)
    self.rates: dict[str, float] = dict(DEFAULT_RATES)
    self.last_sent: dict[str, float] = defaultdict(float)
    self.dropped = 0
    self.sent = 0
    self.peer = ws._req.remote if hasattr(ws, "_req") else "?"
    self.force_params = False

  def push(self, frame: bytes):  # called on the event loop
    try:
      self.q.put_nowait(frame)
    except asyncio.QueueFull:
      self.dropped += 1


class VideoClient:
  def __init__(self, ws, cam):
    self.ws = ws
    self.cam = cam
    self.hevc = False
    self.q: asyncio.Queue = asyncio.Queue(maxsize=VIDEO_QUEUE)
    self.need_key = True
    self.dropped = 0
    self.sent = 0

  def push(self, frame: bytes, keyframe: bool):
    if self.need_key and not keyframe:
      return
    if self.q.full():
      # fell behind: flush and resync on the next keyframe
      while not self.q.empty():
        self.q.get_nowait()
      self.dropped += 1
      self.need_key = True
      if not keyframe:
        return
    self.need_key = False
    self.q.put_nowait(frame)


def _flag(v):
  if isinstance(v, bool) or v is None:
    return v
  return {"1": True, "0": False, "true": True, "false": False}.get(str(v).strip().lower())


def egpu_params(active, loading) -> dict:
  """The tablet's eGPU icon reads Dom's UsbGpuActive / UsbGpuLoading / UsbGpuCompiled. 7.0 has ChestnutActive (set by
  modeld once the big model loaded or failed; cleared at each start) and ChestnutLoading, and no "compiled" param: a
  big model is loading or modeld has decided, so the icon shows (gray loading, green active, orange fell back)."""
  active, loading = _flag(active), bool(_flag(loading))
  return {"UsbGpuActive": active is True, "UsbGpuLoading": loading, "UsbGpuCompiled": loading or active is not None}


GUARD_SERVICES = ("selfdriveState", "deviceState", "carControl")


def _want_key(c):
  c.need_key = True


def _num(v, default: float) -> float:
  try:
    v = float(v if v is not None else default)
  except (TypeError, ValueError):
    return default
  return v if math.isfinite(v) else default


def _openpilot_version():
  from openpilot.common.version import get_version
  return get_version()


class Hub:
  """Owns msgq sockets + the reader thread. Fan-out happens on the asyncio loop via call_soon_threadsafe."""

  def __init__(self, loop):
    self.loop = loop
    self.params = Params()
    self.params_mem = compat.MemParams()   # 7.0 has no memory params: built from messages (compat.py)
    self.translator = compat.Translator(self.params, toggles=self._toggles)
    # the tablet's navigation map (nav_link.py): StarPilot 7's own routes, traffic and steps
    from openpilot.starpilot.system.starview.nav_link import NavLink, remove_leftovers
    self.nav = NavLink(newest=self.params_mem.navigation)
    threading.Thread(target=remove_leftovers, name="starview-oldfiles", daemon=True).start()
    self._param_keys = None
    self.last_params_json = None
    self.lock = threading.Lock()
    self.socks: dict[str, messaging.SubSocket] = {}
    self.sock_conflate: dict[str, bool] = {}
    self.data_clients: set[DataClient] = set()
    self.video_clients: dict[str, set[VideoClient]] = {c: set() for c in VIDEO_CAMS}
    self.stats = defaultdict(lambda: {"msgs": 0, "bytes": 0})
    self.rate_win = defaultdict(lambda: [time.monotonic(), 0, 0])  # t0, msgs, bytes
    self.rates_out: dict[str, tuple[float, float]] = {}
    self.t_start = time.monotonic()
    self.cpu_mark = (time.monotonic(), time.process_time())
    self.cpu_pct = 0.0
    self.wanted_services: set[str] = set()
    self.live = False
    self.drive_hold = False   # tablet attached at the start of a drive: video encoder kept on for the whole drive
    self._vh = None           # video health sockets (camera frames vs recording encoder output)
    self._cam_t = 0.0
    self._enc_t = 0.0
    self._enc_ok_since = None
    self._stall_since = None
    self.enc_stall_s = 0.0    # > 0: cameras deliver frames but the recording encoder has put out nothing for this long
    # a stall: live video off, encoderd restarted when openpilot isn't steering (encoder_restart.py, patch 85)
    self.enc_fix = encoder_restart.Recovery(log=cloudlog.warning)
    self.edge_cue, self._edge_t = border_cues.NONE, 0.0   # the status border's pulse for the tablet (border_cues.py)
    self.edge_cues = border_cues.Cues()                   # its Boost on / off timing between ticks
    self.edge_color = ""                                  # its colour (rrggbb), as the comma four's (border_cues.py)
    self.replay_raw: dict = {}                            # a recorded drive's newest messages, for the border's cue / colour
    self._edge_aol_sock = None                            # aolAxisState for the colour (Always On Lateral's latch)
    self.edge_width = border_cues.BorderWidth()           # Galaxy's border width, read every 5 s
    self.conf_state = confidence.Confidence()             # the comma four's model confidence (confidence.py)
    self.conf = (confidence.NONE, None)                   # (colour, value) for the tablet's Model confidence widget
    self.wipers, self._wipers_t = None, 0.0               # auto wipers' status for the tablet's widget (auto_wipers.py)
    self.torque_scale = torque_scale.TorqueScale()      # the steering command's full scale (torque wheel, patch 101)
    self.live_off_at = None   # monotonic time the livestream encoder may be switched off (hold after the last video client)
    self.ops = DeviceOps(self.params, self.params_mem)
    self.tablet_mode = True   # tablet asks to turn the comma screen off while connected (control action "tablet_mode")
    self.blinker = PicoBlinker()
    from openpilot.starpilot.system.starview.tablet_saver import TabletSaver
    self.saver = TabletSaver(lambda *a, timeout=10: _adb(*a, timeout=timeout))
    # the RTK receiver on the hub (rtk.py): its fix goes to the tablet ("k"), the tablet's NTRIP corrections come back
    from openpilot.starpilot.system.starview.rtk import Rtk
    self.rtk = Rtk()
    self.rtk.start()
    self._flag_t = 0.0
    self.engaged = False
    self.started = False
    self._ble_until = 0.0     # StarLock's Bluetooth stays up this long after the car turns off (window close)
    self._locks = {"mtime": None, "doors": None}
    # StarLock auto-lock (autolock.py): the comma's reading of the phone's Bluetooth signal, and the walk-away logic
    from openpilot.starpilot.system.starview.autolock import AutoLock, PhoneSignal
    self.phone_signal = PhoneSignal()
    self.autolock = AutoLock(lambda cmd, sound, beeps: self._door({"cmd": cmd, "sound": sound, "beeps": beeps}),
                             self.phone_signal.read, log=cloudlog.warning)
    self.fob = None           # the key fob listener (fob.py), started by start_fob
    self.hubpower = None      # the comma's USB port power (hub_power.py), set by hub_power_thread
    # StarView runs as its own service (service.py) and outlives openpilot: deviceState (2 Hz) tells whether it's up
    self.openpilot_down = False
    self._ds_sock = None
    self._ds_t = time.monotonic()
    self._info = {}
    self._info_t = 0.0
    # Always On Lateral steers with openpilot disengaged: from the tablet's own carControl stream when it's fresh
    # (latActive), else one conflated aolAxisState socket made on first need (StarPilot 7 no longer writes
    # starpilotCarState.alwaysOnLateralEnabled, which this read before Dec 1 - it never saw AOL on 7.0)
    self.aol_active = False
    self._aol_t = float("-inf")
    self._aol_sock = None
    # one params snapshot per second shared by every connected tablet (~150 param reads each)
    self._snap_lock = threading.Lock()
    self._snap = None
    self._snap_t = 0.0
    # newest raw message per service (time, bytes): TechStream's "parked?" check reads carState from here instead of
    # opening one more reader
    self.last_raw = {}
    # drive replay (replay.py): a recorded drive to the tablet instead of the live data, parked only. Its own translator,
    # so a replayed starpilotPlan never mixes with the live one; the memory params read the replay while it plays
    # Parked = ignition off (pandaStates), or on with a fresh live carState in P and standing still. The reader keeps
    # the ignition from one conflated pandaStates socket and stops a replay within 0.25 s of the car not being parked.
    self._ps_sock = None
    self._ign = None          # (monotonic time, ignition on) from the newest pandaStates
    self._park_check_t = 0.0
    self._was_replaying = False
    self._blink_held_t = None  # a replay ended with the tablet still asking for a blinker: ignore it until "off"
    self.replay = replay.DriveReplay(on_event=self._replay_event, on_video=self._replay_video, parked=self._parked_for_replay,
                                     keep=self._replay_keep, version=_openpilot_version, hevc=self._replay_hevc)
    self.replay_translator = compat.Translator(self.params, toggles=self._toggles)
    self._replay_routed = None
    self.params_mem.source = lambda service: self.replay.latest(service) if self.replay.active else compat.NO_SOURCE
    self.thread = threading.Thread(target=self._reader, name="starview-reader", daemon=True)
    self.thread.start()

  # ---- socket management (call with lock) ----
  def _ensure_sockets(self):
    want = set(self.wanted_services)
    for cam, svc in VIDEO_CAMS.items():
      if self.video_clients[cam]:
        want.add(svc)
    # conflate (newest-only reads) whenever every client takes this service rate-limited; native-rate
    # subscribers (rate 0) and video need every message, so those sockets stay non-conflated.
    # tablet names -> 7.0 services (compat.py); video sockets are 7.0 names already
    data_src = self.translator.route(self.wanted_services)
    want = (want - set(self.wanted_services)) | data_src
    conflate_ok = {}
    for name in want:
      native = name in VIDEO_CAMS.values() or any(c.rates.get(t) == 0 for c in self.data_clients
                                                  for t in self.translator.by_source.get(name, ()) if t not in compat.BUILT)
      conflate_ok[name] = not native
    for name in want:
      if name in SERVICE_LIST and (name not in self.socks or self.sock_conflate.get(name) != conflate_ok[name]):
        self.socks[name] = messaging.sub_sock(name, conflate=conflate_ok[name])
        self.sock_conflate[name] = conflate_ok[name]
    for name in list(self.socks):
      if name not in want:
        del self.socks[name]
        self.sock_conflate.pop(name, None)


  def recompute_wanted(self):
    with self.lock:
      w = set()
      for c in self.data_clients:
        w.update(k for k, v in c.rates.items() if v is not None and v >= 0)
      self.wanted_services = {s for s in w if compat.known(s)}
      self._ensure_sockets()
      want_live = any(self.video_clients[c] for c in VIDEO_CAMS) or self.drive_hold
    # the big model is compiling: the stream encoder starts once it is done (green or orange), not now
    if getattr(self, "gpu_quiet", False) and not self.live:
      want_live = False
    # Only while the car is on. IsLiveStreaming also keeps camerad running (process_config: camera_run OR livestream):
    # held on for 10 min after parking, a restart inside that window found the cameras half-running -> "Camera
    # Malfunction" (09-25). Parked, the tablet shows the offroad home anyway: switch off at once, no hold.
    onroad = self._onroad()
    if not onroad:
      want_live = False
      self.live_off_at = time.monotonic()
    # the recording encoder stalled (patch 85): live video off at once, back only after the recording runs clean again
    fix = getattr(self, "enc_fix", None)
    if fix is not None and not fix.live_ok(time.monotonic()):
      want_live = False
      self.live_off_at = time.monotonic()
    # Keep the stream encoder running once started: every start of stream_encoderd is a CPU burst that made
    # calibrationd miss its input deadlines -> "Communication Issue" take-overs (158 encoder starts on 09-22/23, each
    # matching a commIssue burst). The app opens/closes video sockets all the time (Scene/Camera, detector, app
    # switching), so it only goes off after LIVE_HOLD_S with no video client at all.
    if want_live:
      self.live_off_at = None
    elif self.live:
      if self.live_off_at is None:
        self.live_off_at = time.monotonic() + LIVE_HOLD_S
      if time.monotonic() < self.live_off_at:
        return
    if want_live != self.live:
      self.live = want_live
      try:
        self.params.put_bool("IsLiveStreaming", want_live)
        if want_live:
          self.params.put_bool("LivestreamRequestKeyframe", True)
      except Exception as e:
        cloudlog.warning(f"starview: params write failed: {e}")
      cloudlog.info(f"starview: IsLiveStreaming={want_live}")

  def _onroad(self):
    if self.openpilot_down:  # IsOnroad keeps whatever openpilot last wrote when it was stopped
      return False
    try:
      return compat.is_onroad(self.params)
    except Exception:
      return False

  AOL_FRESH_S = 1.0

  def _steering(self) -> bool:
    """openpilot engaged, or Always On Lateral steering with it disengaged: no action that restarts or stops it."""
    return self.engaged or self._aol_steering()

  def _aol_steering(self) -> bool:
    """Always On Lateral active now (control actions only). It steers while openpilot is disengaged, so "not engaged"
    alone doesn't mean the car is driven by hand. The tablet's carControl (latActive) when fresh; else aolAxisState,
    which selfdrived publishes only while AOL runs (its lateralActive: AOL steering now) - none within 0.25 s means no
    AOL, so nothing steers but openpilot itself. Not carControl / carState directly: msgq allows 15 readers each and
    they have many."""
    if not self._onroad() and not self.started:
      return False
    if time.monotonic() - self._aol_t < self.AOL_FRESH_S:
      return self.aol_active
    try:
      if self._aol_sock is None:
        self._aol_sock = messaging.sub_sock("aolAxisState", conflate=True, timeout=250)
      msg = messaging.recv_one(self._aol_sock)
      return msg is not None and bool(msg.aolAxisState.lateralActive)
    except Exception as e:
      cloudlog.warning(f"starview: aolAxisState read failed: {e}")
      return True  # can't tell: refuse rather than risk cutting the steering

  def video_health_tick(self):
    """Cameras deliver frames but the encoders put out nothing: on 09-24 both encoders sat silent for minutes (drive
    recording stopped too, the tablet got no video) and nothing said so. Watch the recording encoder's small index
    messages against the road camera's frames and report a stall (params 'i' block -> tablet banner, /status, log)."""
    now = time.monotonic()
    if self._vh is None:
      # the recording encoder's own output: *EncodeIdx is only written into the log, never broadcast (09-24 false alarm)
      self._vh = {n: messaging.sub_sock(n, conflate=True) for n in ("narrowRoadCameraState", "narrowRoadEncodeData") if n in SERVICE_LIST}
    for n, sock in self._vh.items():
      try:
        if sock.receive(non_blocking=True) is not None:
          if n == "narrowRoadCameraState":
            self._cam_t = now
          else:
            self._enc_t = now
      except Exception:
        pass
    try:
      onroad = compat.is_onroad(self.params)
    except Exception:
      onroad = False
    cam_ok = now - self._cam_t < 2.0
    enc_ok = now - self._enc_t < 3.0
    if onroad and enc_ok:
      if self._enc_ok_since is None:
        self._enc_ok_since = now
    else:
      self._enc_ok_since = None
    if onroad and cam_ok and not enc_ok:
      if self._stall_since is None:
        self._stall_since = now
      stall = now - self._stall_since
      if stall >= 10.0 and self.enc_stall_s < 10.0:
        cloudlog.error(f"starview: VIDEO ENCODER STALLED - camera frames arrive but no encoded video for {stall:.0f} s (recording is off)")
      self.enc_stall_s = stall if stall >= 10.0 else 0.0
    else:
      if self.enc_stall_s >= 10.0:
        cloudlog.warning("starview: video encoder output back")
      self._stall_since = None
      self.enc_stall_s = 0.0
    self.encoder_fix_tick(now, onroad)

  def encoder_fix_tick(self, now: float, onroad: bool):
    """A stall: live video off, then encoderd restarted at the first moment openpilot isn't steering (patch 85)."""
    fix = getattr(self, "enc_fix", None)
    if fix is None:
      return
    fix.tick(now, onroad, self.enc_stall_s > 0, self._steering_now)
    live_ok = fix.live_ok(now)
    if live_ok != getattr(self, "_enc_live_ok", True):   # also when the settle time runs out
      self._enc_live_ok = live_ok
      self.recompute_wanted()

  def _steering_now(self) -> bool:
    """For the encoder restart: may openpilot be steering (or driving the pedals) now? In Park (card's last word,
    DRIVER_DOOR) never. Else the tablet's own carControl stream when fresh (enabled, latActive - Always On Lateral too -
    or longActive); without it hardwared's IsEngaged and the AOL check (aolAxisState). Always On Lateral alone (cruise
    not engaged) doesn't count while the van stands still (patch 88): with AOL on all drive the restart waited for Park
    (Dec 2), and at a stop it has nothing to steer - engaged, a stop still waits (openpilot holds the van there). No new
    carControl, carState or selfdriveState reader (msgq allows 15 per service). Can't tell -> steering: wait."""
    try:
      with open(encoder_restart.DRIVER_DOOR) as f:
        if json.load(f).get("park"):
          return False
    except (OSError, ValueError, AttributeError):
      pass
    try:
      t, raw = getattr(self, "last_raw", {}).get("carControl", (None, None))
      if t is not None and 0 <= time.monotonic() - t < 1.0:
        cc = messaging.log_from_bytes(raw).carControl
        if cc.enabled or cc.longActive:
          return True
        return bool(cc.latActive) and not self._standing_still()
      if self.params.get_bool("IsEngaged"):
        return True
      return self._aol_steering() and not self._standing_still()
    except Exception as e:
      cloudlog.warning(f"starview: steering check for the encoder restart: {e}")
      return True

  def _standing_still(self) -> bool:
    """The tablet's carState stream (fresh): the van is stopped. Not fresh -> not known to be stopped."""
    t, raw = getattr(self, "last_raw", {}).get("carState", (None, None))
    if t is None or not 0 <= time.monotonic() - t < 1.0:
      return False
    cs = messaging.log_from_bytes(raw).carState
    return bool(cs.standstill) or cs.vEgo < 0.3

  OPENPILOT_DOWN_S = 5.0

  def openpilot_tick(self):
    """Notice openpilot being stopped (`sudo systemctl stop comma`) or started again; StarView keeps running either way.
    Stopped: forget the car state it left behind, so reboot works and the comma screen isn't held dark. Started again:
    the manager clears IsLiveStreaming on start, so ask for the live video again if a tablet is watching."""
    if self._ds_sock is None:
      self._ds_sock = messaging.sub_sock("deviceState", conflate=True)
    now = time.monotonic()
    try:
      m = self._ds_sock.receive(non_blocking=True)
      if m is not None:
        self._ds_t = now
        # kept current here too: the reader only follows deviceState while a tablet is connected, and StarLock's
        # Bluetooth, auto-lock and lock / unlock go by it without one
        self._set_started(bool(messaging.log_from_bytes(m).deviceState.started))
    except Exception:
      pass
    down = now - self._ds_t > self.OPENPILOT_DOWN_S
    if down != self.openpilot_down:
      self.openpilot_down = down
      cloudlog.info(f"starview: openpilot {'stopped' if down else 'running again'}")
      if down:
        self._set_started(False)
        self.engaged = False
      self.invalidate_params_snapshot()
    if not down and self.live and not self.params.get_bool("IsLiveStreaming"):
      cloudlog.info("starview: openpilot restarted - asking for the live stream again")
      self.live = False
      self.recompute_wanted()
    # webrtcd's start-up teardown would switch the tablet's live video off after 30 s (patch 90): hold it while on
    live_hold.mark(bool(self.live) and not down)

  def drive_hold_tick(self):
    """Warm start: with the tablet attached, switch the video encoder on as the car turns on (still parked) and keep it
    on until the car is off. Its start-up burst (3 camera encoders initialising) came 3 s before a Communication Issue
    on 09-24 when the camera view was first opened mid-drive. Off switch: touch /data/starview/no_drive_hold"""
    if os.path.exists("/data/starview/no_drive_hold"):
      hold = False
    else:
      try:
        onroad = compat.is_onroad(self.params)
      except Exception:
        onroad = False
      with self.lock:
        tablet = bool(self.data_clients)
      # never start the stream encoder together with the recording encoder at ignition (09-24: both went silent):
      # only once recording has put out video cleanly for 30 s; once on, a tablet blip mid-drive doesn't switch it off
      settled = self._enc_ok_since is not None and time.monotonic() - self._enc_ok_since >= 30.0
      hold = onroad and self.enc_stall_s == 0.0 and (self.drive_hold or (tablet and settled))
    onroad_now = self._onroad()
    if onroad_now != getattr(self, "_was_onroad", None):
      self._was_onroad = onroad_now
      if not onroad_now and self.live:
        cloudlog.info("starview: car off - live stream (and the cameras it keeps running) off now")
        self.drive_hold = False
        self.recompute_wanted()
    if hold != self.drive_hold:
      self.drive_hold = hold
      cloudlog.info(f"starview: drive hold {'ON' if hold else 'OFF'}")
      self.recompute_wanted()

  def request_keyframe(self):
    try:
      self.params.put_bool("LivestreamRequestKeyframe", True)
    except Exception:
      pass

  # ---- reader thread ----
  def _reader(self):
    while True:
      with self.lock:
        socks = dict(self.socks)
      if not socks:
        self.edge_cue = border_cues.NONE
        self.conf = (confidence.NONE, None)
        time.sleep(0.2)
        now = time.monotonic()
        self.replay_tick(now)
        self.tablet_flag_tick(now)
        if self.live and self.live_off_at is not None and now >= self.live_off_at:
          self.recompute_wanted()
        continue
      time.sleep(TICK_S)  # fixed tick: far cheaper than waking on every one of the 100 Hz messages
      now = time.monotonic()
      for name, sock in socks.items():
        try:
          if self.sock_conflate.get(name):
            m = sock.receive(non_blocking=True)
            msgs = [m] if m is not None else []
          else:
            msgs = messaging.drain_sock_raw(sock)
        except Exception as e:
          cloudlog.exception(f"starview: recv {name}: {e}")
          continue
        if not msgs:
          continue
        self.last_raw[name] = (now, msgs[-1])
        if name == "carState":
          self._rtk_speed(msgs[-1])
        st = self.stats[name]
        st["msgs"] += len(msgs)
        st["bytes"] += sum(len(m) for m in msgs)
        rw = self.rate_win[name]
        rw[1] += len(msgs)
        rw[2] += sum(len(m) for m in msgs)
        if now - rw[0] >= 2.0:
          self.rates_out[name] = (rw[1] / (now - rw[0]), rw[2] / (now - rw[0]))
          rw[0], rw[1], rw[2] = now, 0, 0
        if name in GUARD_SERVICES:
          self._guard(name, msgs[-1], now)
        if self._replaying():
          continue   # a recorded drive is playing to the tablet: live data only for the guards (above)
        if name in VIDEO_CAMS.values():
          self._fanout_video(name, msgs)
        if name in self.translator.by_source:
          for tname, tmsgs in self.translator.feed(name, msgs, now):
            if tname != name:
              self.last_raw[tname] = (now, tmsgs[-1])
            self._fanout_data(tname, tmsgs, now)
      self.replay_tick(now)
      self.tablet_flag_tick(now)
      self.gpu_quiet_tick(now)
      self.edge_tick(now)
      if self.live and self.live_off_at is not None and now >= self.live_off_at:
        self.recompute_wanted()
      # cpu accounting
      if now - self.cpu_mark[0] >= 5.0:
        wall = now - self.cpu_mark[0]
        cpu = time.process_time() - self.cpu_mark[1]
        self.cpu_pct = 100.0 * cpu / wall  # percent of ONE core
        self.cpu_mark = (now, time.process_time())

  GPU_QUIET_MAX_S = 240.0  # covers a first big-model start, which compiles for up to 180 s

  def gpu_quiet_tick(self, now):
    """While the big model loads (the eGPU icon gray), StarView gives the comma's processor to it: no camera video to the
    tablet (and the stream encoder starts only afterwards), the other data at 5 Hz at most. It ends when the comma says
    the model is ready (green) or fell back (orange) - at the latest after 3 minutes. Loading compiles the model on the
    comma's CPU against a 60 s limit; with every core busy it missed it and fell back to the small model."""
    if now - getattr(self, "_gq_t", 0.0) < 0.5:
      return
    self._gq_t = now
    try:
      state = self._chestnut_display()["ChestnutState"] if self.started and not self._replaying() else ""
    except Exception:
      state = ""
    loading = state == "loading"
    if not loading:
      self._gq_since, self._gq_capped = None, False
    elif getattr(self, "_gq_since", None) is None:
      self._gq_since = now
    if loading and now - self._gq_since > self.GPU_QUIET_MAX_S and not getattr(self, "_gq_capped", False):
      self._gq_capped = True
      cloudlog.warning("starview: big model still loading after 3 min - tablet video back on")
    quiet = loading and not getattr(self, "_gq_capped", False)
    if quiet != getattr(self, "gpu_quiet", False):
      self.gpu_quiet = quiet
      cloudlog.info(f"starview: big model {'loading - tablet video paused' if quiet else 'done (' + (state or 'off') + ') - tablet video back'}")
      self.recompute_wanted()
      if not quiet:
        self._video_resync()       # the tablet's video picks up again at the next keyframe
      self.invalidate_params_snapshot()
      with self.lock:
        for c in self.data_clients:
          c.force_params = True

  TABLET_FLAG = "/dev/shm/starview_tablet"

  def tablet_flag_tick(self, now):
    """heartbeat for the comma UI's tablet mode: file mtime refreshed every second while a tablet shows the road view"""
    if now - self._flag_t < 1.0:
      return
    self._flag_t = now
    with self.lock:
      # a connected tablet counts, even while its road view is hidden behind Settings/Terminal/Files
      connected = bool(self.data_clients)
    if connected:
      self._tablet_seen = now
    self._reopen_check(now, connected)
    # Parked: hold 30 s through app switches / reconnects (every drop used to light the comma screen up again).
    # Driving: no hold, so the comma screen comes back within ~5 s (the UI's staleness limit) if the tablet dies.
    hold_s = 0.0 if (self.started or self._onroad()) else 30.0
    on = self.tablet_mode and (connected or now - getattr(self, "_tablet_seen", -1e9) < hold_s)
    if on != getattr(self, "_flag_logged", None):
      self._flag_logged = on
      cloudlog.info(f"starview: tablet flag {'ON' if on else 'OFF'} (clients {len(self.data_clients)}, mode {self.tablet_mode})")
    try:
      if on:
        with open(self.TABLET_FLAG, "w") as f:
          f.write(str(time.time()))  # noqa: TID251  a wall-clock stamp, read by the comma UI
      elif os.path.exists(self.TABLET_FLAG):
        os.unlink(self.TABLET_FLAG)
    except OSError:
      pass

  REOPEN_AFTER_S = 8.0     # no tablet connection this long with the car on -> look whether StarView is gone
  REOPEN_EVERY_S = 20.0
  REOPEN_TRIES = 5

  def _reopen_check(self, now, connected):
    """StarView back on the tablet when it disappeared while the car is on: it updated itself (Android closes an app to
    replace it and doesn't open it again) or crashed. Only after a tablet was connected in the last 5 min, only while
    started and in tablet mode, and only when StarView's process is gone (a driver who switched to another app keeps
    it - the connection drops then too). Never over another app: only when the tablet shows its home screen, the
    lock screen or nothing it can tell (else it looks again 20 s later, as long as the 5 min last). Every 20 s, 5 tries
    per drop, in a thread (adb can take seconds)."""
    if connected or not (self.started and self.tablet_mode):
      self._reopen_tries = 0
      return
    gone = now - getattr(self, "_tablet_seen", -1e9)
    if gone < self.REOPEN_AFTER_S or gone > 300.0 or getattr(self, "_reopen_tries", 0) >= self.REOPEN_TRIES:
      return
    if now - getattr(self, "_reopen_t", -1e9) < self.REOPEN_EVERY_S or getattr(self, "_reopen_busy", False):
      return
    if shutil.which("adb") is None or not os.path.isdir(ADB_HOME):
      return
    self._reopen_t = now
    self._reopen_tries = getattr(self, "_reopen_tries", 0) + 1
    self._reopen_busy = True

    def run():
      try:
        r = _adb("shell", "pidof", STARVIEW_PKG)
        if r is None:
          return                              # tablet not reachable over adb
        if r.stdout.strip():
          self._reopen_tries = self.REOPEN_TRIES   # still running (the driver went to another app): leave it
          return
        front = _tablet_front()
        if not _may_cover(front):
          self._reopen_tries -= 1                  # another app is in front: never pop up over it; look again later
          return
        awake = _tablet_awake()
        cloudlog.warning(f"starview: StarView gone with the car on -> tablet: {_tablet_wake(bool(awake))}")
      except Exception as e:
        cloudlog.warning(f"starview: reopen: {e}")
      finally:
        self._reopen_busy = False
    threading.Thread(target=run, name="starview-reopen", daemon=True).start()

  # ---- drive replay ----
  def _replaying(self) -> bool:
    r = getattr(self, "replay", None)
    return r is not None and r.active

  IGN_FRESH_S = 1.5

  def _ignition_tick(self, now):
    """Reader thread only (one socket, one thread)."""
    try:
      if self._ps_sock is None:
        self._ps_sock = messaging.sub_sock("pandaStates", conflate=True)
      raw = self._ps_sock.receive(non_blocking=True)
      if raw is not None:
        pss = messaging.log_from_bytes(raw).pandaStates
        self._ign = (now, any(p.ignitionLine or p.ignitionCan for p in pss))
    except Exception as e:
      cloudlog.warning(f"starview: pandaStates read failed: {e}")

  def _rtk_speed(self, raw: bytes) -> None:
    """The car's speed for the RTK receiver's sensor fusion (rtk.py), 10x a second while its speed feed is on."""
    rtk = getattr(self, "rtk", None)
    if rtk is None or not rtk.wants_speed():
      return
    try:
      ev = messaging.log_from_bytes(raw)
      cs = ev.carState
      rtk.speed(cs.vEgoRaw, str(cs.gearShifter) == "reverse", ev.logMonoTime)   # wheel speeds as they are, not filtered
    except Exception as e:
      cloudlog.warning(f"starview: rtk speed: {e}")

  def _car_moving(self) -> bool:
    got = self.last_raw.get("carState")
    if got is None or time.monotonic() - got[0] > 1.0:
      return False
    try:
      return abs(messaging.log_from_bytes(got[1]).carState.vEgo) > 1.0
    except Exception:
      return False

  def _parked_for_replay(self) -> bool:
    """Ignition off, or on with the live carState in P and standing still. No fresh pandaStates (pandad not running,
    openpilot stopped) can't tell what the car is doing: not parked."""
    now = time.monotonic()
    ign = self._ign
    if ign is None or now - ign[0] > self.IGN_FRESH_S:
      return False
    if not ign[1]:
      return True
    got = self.last_raw.get("carState")
    if got is None or now - got[0] > 1.0:
      return False
    try:
      cs = messaging.log_from_bytes(got[1]).carState
      return str(cs.gearShifter) == "park" and abs(cs.vEgo) < 0.3
    except Exception:
      return False

  def replay_tick(self, now):
    """Reader thread: ignition, the parked guard 4x a second (a segment load takes seconds on the replay thread),
    and a clean video switch whenever a replay starts or ends."""
    self._ignition_tick(now)
    active = self._replaying()
    if active and now - self._park_check_t >= 0.25:
      self._park_check_t = now
      if not self._parked_for_replay():
        self.replay.request_stop("the car isn't parked - replay stopped")
        active = False
    if active != self._was_replaying:
      self._was_replaying = active
      if not active:
        self._blink_held_t = now   # whatever the tablet still holds came from the replay
      self._video_resync()
      self.invalidate_params_snapshot()

  def _video_resync(self):
    """Replay <-> live: the road video clients wait for a keyframe of the new stream (other size, other encoder)."""
    with self.lock:
      clients = list(self.video_clients["road"])
    for c in clients:
      self.loop.call_soon_threadsafe(_want_key, c)
    self.request_keyframe()

  def _replay_hevc(self) -> bool:
    """Every road video client decodes HEVC: replay the full-size fcamera.hevc (qcamera.ts is 526x330 at 256 kbit/s)."""
    with self.lock:
      clients = list(self.video_clients["road"])
    return all(getattr(c, "hevc", False) for c in clients)

  def _replay_keep(self):
    """The 7.0 services the tablet asks for now: only these are read out of a replayed segment (None: all)."""
    with self.lock:
      wanted = set(self.wanted_services)
    keep = {s for n in wanted for s in compat.sources(n)}
    return keep or None

  def _replay_event(self, name, raw, now):
    if name in border_cues.SOURCES:
      if getattr(self, "replay_raw", None) is None:
        self.replay_raw = {}
      self.replay_raw[name] = (now, raw)   # the border's cue and colour follow the recorded drive (edge_tick)
    with self.lock:
      wanted = frozenset(self.wanted_services)
    if wanted != self._replay_routed:
      self._replay_routed = wanted
      self.replay_translator.route(set(wanted))
    if name in self.replay_translator.by_source:
      for tname, tmsgs in self.replay_translator.feed(name, [raw], now):
        self._fanout_data(tname, tmsgs, now)

  def _replay_video(self, payload, key):
    with self.lock:
      clients = list(self.video_clients["road"])
    for c in clients:
      self.loop.call_soon_threadsafe(c.push, payload, key)

  def replay_action(self, act, req) -> dict:
    r = self.replay
    if act == "replay_list":
      return {"ok": True, "drives": r.drives(), "replay": r.status()}
    if act == "replay_start":
      ack = r.start(str(req.get("route", "")), _num(req.get("at"), 0.0), _num(req.get("speed"), 1.0))
      if ack.get("ok"):
        self.blinker.set("off")    # nothing of a live blinker hold carries into the replay
        self._was_replaying = True
        self._video_resync()
    else:
      ack = r.control(str(req.get("op", "")), _num(req.get("value"), 0.0))
    self.invalidate_params_snapshot()
    return ack

  def _ui_export(self, req) -> dict:
    """A drive's video with the comma's screen on it and only the pieces ticked on the tablet (ui_export.py, patch 117).
    Parked only, like Galaxy's exports (the replay owner runs only offroad). Starting one pauses the tablet's own replay
    (both would read the same drive at once); allow_record lets the tablet record its own screen (its exports of the
    tablet's screen)."""
    if self.started:
      return {"ok": False, "carOn": True, "error": "Videos are made with the car off."}
    ex = getattr(self, "ui_exports", None)
    if ex is None:
      ex = self.ui_exports = ui_export.Exports()
    if req.get("op") == "start" and getattr(self, "replay", None) is not None and self.replay.active:
      self.replay.control("pause")
    return ex.action(req, adb=_adb)

  def _chestnut_display(self) -> dict:
    """The tablet's GPU icon the way the comma's own screen decides it (compat.chestnut_state): green driving on the
    big model, gray loading, orange "GPU!" when it fell back to the small model, and the reason when the comma has one."""
    started = bool(self.started)
    present = bool(getattr(self, "chestnut_present", False))
    if started != getattr(self, "_cn_started", None):
      self._cn_started, self._cn_present_at_start, self._cn_output_seen = started, present, False
    self._cn_present_at_start = self._cn_present_at_start or present
    m = self.params_mem._newest("drivingModelData")
    fresh = m is not None and time.monotonic_ns() - m[1].logMonoTime < 1_000_000_000
    big = bool(m[1].drivingModelData.big) if m is not None else False
    if fresh and big:
      self._cn_output_seen = True
    why = next((k for k in compat.CHESTNUT_ALERTS if self._read_param(self.params, k) is not None), "")
    state = compat.chestnut_state(started, present, self._cn_present_at_start, fresh, big, m is not None, self._cn_output_seen,
                                  _flag(self._read_param(self.params, "ChestnutActive")), bool(_flag(self._read_param(self.params, "ChestnutLoading"))),
                                  bool(why))
    return {"ChestnutState": state, "ChestnutWhy": why.removeprefix("Offroad_Chestnut")}

  def _guard(self, name, raw, now):
    """The newest live one, so the settings actions honour the engaged / onroad / Always On Lateral guards (read in the
    reader, so they stay live while a recorded drive plays to the tablet)."""
    try:
      evt = messaging.log_from_bytes(raw)
      if name == "selfdriveState":
        self.engaged = bool(evt.selfdriveState.enabled)
      elif name == "deviceState":
        self._set_started(bool(evt.deviceState.started))
        self.chestnut_present = bool(evt.deviceState.chestnutPresent)
      else:   # carControl: steering while disengaged is Always On Lateral
        self.aol_active, self._aol_t = bool(evt.carControl.latActive), now
    except Exception:
      pass

  def _fanout_data(self, name, msgs, now):
    with self.lock:
      clients = list(self.data_clients)
    if not clients:
      return
    quiet = getattr(self, "gpu_quiet", False)     # the big model is loading: 5 Hz at most (gpu_quiet_tick)
    prefix = bytes([len(name)]) + name.encode()
    # rate limiting: deliver at most `rate` Hz per client; always deliver the newest of a burst
    for c in clients:
      rate = c.rates.get(name)
      if rate is None:
        continue
      if quiet and (rate <= 0 or rate > 5.0):
        rate = 5.0
      if rate <= 0:
        for m in msgs:
          self.loop.call_soon_threadsafe(c.push, prefix + m)
        c.sent += len(msgs)
      else:
        # schedule-based limiter: deliver when the next slot is due, then advance the slot by one period
        # (never more than one period behind `now`, so a stall doesn't cause a burst afterwards)
        period = 1.0 / rate
        due = c.last_sent[name]
        if now >= due:
          c.last_sent[name] = due + period if due + period > now else now
          self.loop.call_soon_threadsafe(c.push, prefix + msgs[-1])
          c.sent += 1

  def _fanout_video(self, name, msgs):
    if getattr(self, "gpu_quiet", False):
      return    # the big model is loading (gpu_quiet_tick): the tablet's camera video waits
    cam = next(k for k, v in VIDEO_CAMS.items() if v == name)
    with self.lock:
      clients = list(self.video_clients[cam])
    if not clients:
      return
    for m in msgs:
      try:
        evt = messaging.log_from_bytes(m)
        ed = getattr(evt, evt.which())
        idx = ed.idx
        key = bool(idx.flags & V4L2_BUF_FLAG_KEYFRAME)
        hdr = VIDEO_HDR.pack(idx.frameId & 0xffffffff, idx.timestampEof, ed.unixTimestampNanos,
                             1 if key else 0, ed.width, ed.height)
        payload = hdr + (ed.header + ed.data if key else ed.data)
      except Exception as e:
        cloudlog.exception(f"starview: video parse: {e}")
        continue
      for c in clients:
        self.loop.call_soon_threadsafe(c.push, payload, key)


  # ---- params snapshot + control ----
  def _read_param(self, p, key):
    try:
      v = p.get(key)
    except Exception:
      return None
    if v is None:
      return None
    if isinstance(v, bytes):
      try:
        v = v.decode("utf-8")
      except Exception:
        return None
    return v

  EDGE_EVERY = 0.1

  def edge_tick(self, now: float) -> None:
    """10x a second from the relay loop: which pulse the comma's border would show (curve / boost / none) and its colour
    (border_cues.py) - from the live drive, or while a recorded drive plays to the tablet from that drive's messages."""
    if now - self._edge_t < self.EDGE_EVERY:
      return
    self._edge_t = now
    replaying = self._replaying()
    if not replaying:
      self._aol_axis_tick(now)
    cues = self.edge_cues
    if hasattr(cues, "long_control"):
      if (self.started or replaying) and cues.long_control is None:
        cp = self.ops.car_params() if getattr(self, "ops", None) is not None else None
        cues.long_control = bool(cp.openpilotLongitudinalControl) if cp is not None else True
      elif not (self.started or replaying):
        cues.long_control = None
    self.edge_cue = cues.update(getattr(self, "replay_raw", {}) if replaying else self.last_raw, now)
    self.edge_color = getattr(cues, "color", "")
    self.conf = self.conf_state.update(self.last_raw, now) if not self._replaying() else (confidence.NONE, None)
    if now - self._wipers_t >= 0.25:
      self._wipers_t = now
      self.wipers = self._wipers_status() if self.started and not self._replaying() else None

  def _aol_axis_tick(self, now: float) -> None:
    """Always On Lateral's latch for the border's colour: the newest aolAxisState (selfdrived sends it only while AOL
    runs), read without waiting from a conflated socket of its own, made once openpilot is started."""
    if not self.started:
      return
    try:
      if getattr(self, "_edge_aol_sock", None) is None:
        self._edge_aol_sock = messaging.sub_sock("aolAxisState", conflate=True)
      raw = self._edge_aol_sock.receive(non_blocking=True)
      if raw is not None:
        self.last_raw["aolAxisState"] = (now, raw)
    except Exception as e:
      cloudlog.warning(f"starview: aolAxisState for the border: {e}")

  @staticmethod
  def _wipers_status():
    """The auto wipers watcher's status (auto_wipers.py writes it once a second and on every change), trimmed for the
    widget: m mode, st what it's doing, lv level, iv seconds between single wipes, wet / thr the glass and the line,
    wpm wipes a minute the camera sees, would (watch mode). None when the watcher isn't running."""
    from openpilot.starpilot.system.starview import auto_wipers
    st = auto_wipers.read_status()
    if st is None:
      return None
    return {k: st.get(k) for k in ("m", "st", "lv", "iv", "wet", "thr", "wpm", "would") if k in st}

  def live_info(self) -> dict:
    """The \"i\" block's fields that change many times a second: laid over the cached snapshot at every push, so they go
    out at once without the whole snapshot (~150 param reads) being built again."""
    lv, value = getattr(self, "conf", (confidence.NONE, None))
    return {"edge": getattr(self, "edge_cue", border_cues.NONE), "edgeC": getattr(self, "edge_color", ""),
            "confLv": lv, "conf": value, "wip": getattr(self, "wipers", None)}

  def _auto_wipers(self, req: dict) -> dict:
    """The tablet's wipers widget (fork patch 99): op "status" - its settings and what the watcher is doing; op "set" -
    any of mode (off / watch / auto), sens (1 - 10), rear (0 / 2 / 4 / 6), stopSlow / hwyFast / tap (true / false),
    max (lo / hi). Changeable while driving: the watcher reads them within a second."""
    from openpilot.starpilot.system.starview import auto_wipers
    op = req.get("op", "status")
    if op == "set":
      try:
        settings = auto_wipers.save_settings({k: v for k, v in req.items() if k not in ("action", "op")})
        if req.get("mode") in auto_wipers.MODES:
          auto_wipers.mode_picked()      # the last one touched wins, the tablet or the wiper stalk (patch 128)
      except (ValueError, OSError) as e:
        return {"ok": False, "error": str(e)}
    elif op == "status":
      settings = auto_wipers.load_settings()
    else:
      return {"ok": False, "error": "bad op"}
    return {"ok": True, "settings": settings, "status": self._wipers_status() if self.started else None,
            "carOn": bool(self.started)}

  def params_snapshot(self):
    """Every data client asks once a second; build it at most once per ~second for all of them."""
    with self._snap_lock:
      now = time.monotonic()
      if self._snap is None or now - self._snap_t >= 0.9:
        self._snap = self._build_params_snapshot()
        self._snap_t = now
      return self._snap

  def ops_info_dirty(self):
    self._info_t = 0.0
    self.invalidate_params_snapshot()

  def invalidate_params_snapshot(self):
    with self._snap_lock:
      self._snap = None  # an action changed something: the next snapshot is read fresh

  MODEL_LABEL_EVERY = 10.0

  def _model_label(self) -> str:
    """The driving model's name for the tablet's home screen, as 7.0's own home shows it (DrivingModelName is gone)."""
    now = time.monotonic()
    cached = getattr(self, "_model_label_cache", None)
    if cached is not None and now - cached[0] < self.MODEL_LABEL_EVERY:
      return cached[1]
    label = ""
    try:
      from openpilot.starpilot.models.runtime import ModelStatusSource
      from openpilot.starpilot.ui.models_state import home_model_label
      if getattr(self, "_model_source", None) is None:
        self._model_source = ModelStatusSource(self.params)
      label = home_model_label(self._model_source.snapshot())
      if label == "Driving model unavailable":
        label = ""
    except Exception as e:
      cloudlog.warning(f"starview: model label: {e}")
    self._model_label_cache = (now, label)
    return label

  def _keys(self):
    if self._param_keys is None:
      try:
        self._param_keys = {k.decode() if isinstance(k, bytes) else k for k in self.params.all_keys()}
      except Exception:
        self._param_keys = set(UI_PARAMS_PERSISTENT)
    return self._param_keys

  def _toggles(self):
    """The few StarPilot toggles the tablet reads from starpilotPlan.starpilotToggles, from 7.0's settings."""
    t = {"use_turn_desires": True}   # 7.0: route turns always give the turn desire (navigation/intent.py)
    try:
      from openpilot.starpilot.lateral.lane_change_preferences import effective, read_saved
      pol = effective(read_saved(self.params))
      t["minimum_lane_change_speed"] = float(pol.minimum_speed_mps)
    except Exception:
      pass
    return t

  def _build_params_snapshot(self):
    out = {"type": "params", "p": {}, "m": {}}
    keys = self._keys()
    out["p"]["IsOnroad"] = compat.is_onroad(self.params)
    try:  # the tablet's drive state buttons show the old ForceOnroad / ForceOffroad pair
      from openpilot.starpilot.drive_state.owner import DriveStateOwner
      from openpilot.starpilot.storage import starpilot_storage_root
      mode = DriveStateOwner(self.params, starpilot_storage_root() / "drive-state").snapshot().mode.value
      out["p"]["ForceOnroad"], out["p"]["ForceOffroad"] = mode == "onroad", mode == "offroad"
    except Exception:
      pass
    for k in UI_PARAMS_PERSISTENT:
      if k not in keys:
        continue
      v = self._read_param(self.params, k)
      if v is not None:
        out["p"][k] = v
    out["p"].update(egpu_params(self._read_param(self.params, "ChestnutActive"), self._read_param(self.params, "ChestnutLoading")))
    try:
      out["p"].update(self._chestnut_display())
      out["p"]["GpuQuiet"] = bool(getattr(self, "gpu_quiet", False))
    except Exception as e:
      cloudlog.warning(f"starview: chestnut state: {e}")
    for k in UI_PARAMS_MEMORY:
      v = self._read_param(self.params_mem, k)
      if v is not None:
        out["m"][k] = v
    now = time.monotonic()
    if now - self._info_t > 5.0:
      self._info_t = now
      try:
        self._info = self.ops.info()
      except Exception as e:
        cloudlog.warning(f"starview: info: {e}")
    fix = getattr(self, "enc_fix", None)
    out["i"] = dict(self._info, engaged=self.engaged, onroad=self.started, encStall=round(self.enc_stall_s),
                    encFix=fix.report() if fix is not None else "",   # patch 85: what the encoder restart is doing
                    edgeW=border_cues.width_for(self),   # Galaxy's border width, for the tablet's frame (2.92.2)
                    edgeM=border_cues.motion_for(self),  # Galaxy's border animations: "" / "reduce" / "off" (Dec 22)
                    epsMax=torque_scale.for_hub(self),   # this drive's steering limit, for the torque wheel (2.95.0)
                    **self.live_info(),   # the border's pulse and the model confidence (confidence.py), as at pushes
                    openpilot=not self.openpilot_down, sp7=True)   # sp7: StarPilot 7 meanings (the tablet adapts a few cards)
    name = self._model_label()
    if name:
      out["p"]["DrivingModelName"] = name
    rtk = getattr(self, "rtk", None)
    k = rtk.status() if rtk is not None else None
    if k is not None:
      out["k"] = k                    # the RTK receiver (rtk.py); absent = none on this comma
    r = getattr(self, "replay", None)
    if r is not None:
      out["r"] = r.status()           # also tells the tablet this comma can replay drives
      if r.active:
        out["p"]["IsOnroad"] = True   # the tablet shows the drive screens, as when that drive was recorded
    return out

  def _slc_action(self, req: dict) -> dict:
    """Big UI's speed-limit buttons from the tablet (Accept / Decline / Use limit N): handed to the native UI the way the
    car screen's taps are (SlcActionSender in projection_slc_action.py, same datagram). The native UI checks each one
    against the live slcState (session, decision, presentation) and publishes it; a stale or mismatched tap does
    nothing. Not imported from there: that module pulls in the whole onroad UI (raylib, the MPC) - too heavy here."""
    if not self.started:
      return {"ok": False, "error": "Speed limit buttons work while driving."}
    try:
      kind, session = str(req["kind"]), str(req["session"])
      decision, presentation, speed = int(req["decision"]), int(req["presentation"]), float(req["speed"])
    except (KeyError, TypeError, ValueError):
      return {"ok": False, "error": "bad speed limit action"}
    if (kind not in SLC_ACTION_KINDS or not session or len(session) > 128 or presentation <= 0 or decision < 0 or
        not math.isfinite(speed) or speed <= 0):
      return {"ok": False, "error": "bad speed limit action"}
    payload = json.dumps({"kind": kind, "session": session, "decision": decision, "presentation": presentation,
                          "speed": speed}).encode()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
      sock.setblocking(False)
      sock.sendto(payload, SLC_ACTION_SOCKET)
    except OSError:
      return {"ok": False, "error": "The comma's screen isn't taking speed limit taps right now."}
    finally:
      sock.close()
    return {"ok": True}

  def autolock_settings(self, new=None) -> dict:
    """StarLock's auto-lock settings (saved in /data/starview/autolock.json) and what it's doing now."""
    from openpilot.starpilot.system.starview import autolock
    try:
      cfg = autolock.save_config(new) if new is not None else autolock.load_config()
    except (ValueError, OSError) as e:
      return {"ok": False, "error": str(e)}
    return {"ok": True, "config": cfg, "status": self.autolock.status()}

  BLE_AFTER_OFF_S = 30 * 60

  def _set_started(self, started: bool) -> None:
    if self.started and not started:
      self._ble_until = time.monotonic() + self.BLE_AFTER_OFF_S
    self.started = started

  def ble_wanted(self) -> bool:
    """StarLock's Bluetooth: while openpilot is started, and for 30 min after the car turns off - the window close only
    works with the car off."""
    return self.started or time.monotonic() < self._ble_until

  def window_close(self, hold: bool) -> dict:
    """StarLock's hold-to-close (relay 3 = the driver's door key held to lock, PicoBlinker.window). Repeated every
    250 ms while held; released 1.2 s after the last (StarLock sends stop when the finger lifts). Only with the car
    off: that's when the Sienna's key-close works."""
    if hold and self.started:
      return {"ok": False, "error": "Windows close with the car off (like holding the key in the door)."}
    try:
      return self.blinker.window(hold)
    except Exception as e:      # RuntimeError / OSError / termios.error: the relay box isn't there or went away
      return {"ok": False, "error": str(e)}

  OFFLINE_CHECK_S = 30.0

  def offline(self, on) -> dict:
    """The tablet's "Comma offline" switch (offline.py: no internet except GitHub and Mapbox, put back at every boot by
    the sv-offline service, installed here when it's switched on). {"ok", "on", "boot", "door"} - "door": the model /
    sound download door (offline.door_status)."""
    try:
      if on is True:
        offline_mode.on()
        if not offline_mode.boot_installed():
          offline_mode.install()
      elif on is False:
        offline_mode.off()
      return {"ok": True, "on": offline_mode.active(), "boot": offline_mode.boot_installed(), "door": offline_mode.door_status()}
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
      return {"ok": False, "error": str(e)[:200]}

  def offline_door(self, req: dict) -> dict:
    """{"close": true} closes the download door now (also cuts a download that's running); {"autoClose": bool} sets
    whether it closes by itself when the downloads finish (else it stays open, at most offline.DOOR_HOLD_S)."""
    try:
      if "autoClose" in req:
        offline_mode.set_auto_close(bool(req["autoClose"]))
        if req["autoClose"]:
          offline_mode.door_expire()     # turning it back on also closes a door that was only held open
      if req.get("close"):
        offline_mode.door_close()
      return {"ok": True, "door": offline_mode.door_status()}
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
      return {"ok": False, "error": str(e)[:200]}

  OFFLINE_TIME_S = 1800.0     # time servers looked up again / clock checked
  OFFLINE_TIME_RETRY_S = 60.0  # ... sooner while that failed (no network yet after a boot)

  def offline_tick(self, now: float) -> None:
    """Every 30 s (tablet_flag_thread): close a download door that was held open too long, and - car off, offline
    mode on - put the boot service back when it's missing or runs an old copy (an AGNOS update, /data/tools).
    Offline mode on: every OFFLINE_TIME_S the time servers' addresses are refreshed and (car off) the clock checked
    against GitHub's - in a thread of its own, the lookups must never hold up this heartbeat."""
    if now - getattr(self, "_offline_t", -1e9) < self.OFFLINE_CHECK_S:
      return
    self._offline_t = now
    offline_mode.door_expire()
    if offline_mode.enabled() and now >= getattr(self, "_offline_time_next", 0.0) and not getattr(self, "_offline_time_busy", False):
      self._offline_time_busy = True
      threading.Thread(target=self._offline_time, args=(now, bool(self.started)), name="starview-offline-time", daemon=True).start()
    if not self.started and offline_mode.enabled() and not getattr(self, "_offline_boot_checked", False):
      self._offline_boot_checked = True
      if not offline_mode.boot_installed():
        offline_mode.install()
        cloudlog.info("starview: offline boot service (re)installed")

  def _offline_time(self, now: float, started: bool) -> None:
    """Time servers' addresses again, and - car off - the clock against GitHub's (driving: GPS sets it, timed.py).
    Next in OFFLINE_TIME_S; sooner after a failure, or while the car is on (so the clock is checked soon after)."""
    wait = self.OFFLINE_TIME_RETRY_S
    try:
      if offline_mode.time_allow() > 0:
        wait = self.OFFLINE_TIME_S
      try:
        added = offline_mode.update_allow()    # AGNOS download hosts (CDN addresses move); never upsets the clock
        if added:
          cloudlog.info(f"starview: offline: {added} new update-server addresses let through")
      except Exception as e:
        cloudlog.warning(f"starview: offline update servers: {e}")
      if started:
        wait = min(wait, 5 * self.OFFLINE_TIME_RETRY_S)
      else:
        off = offline_mode.clock_fix()
        if off:
          cloudlog.warning(f"starview: clock was {off:+.0f} s off - set from GitHub")
    except Exception as e:
      wait = self.OFFLINE_TIME_RETRY_S
      cloudlog.warning(f"starview: offline clock: {e}")
    finally:
      self._offline_time_next = now + wait
      self._offline_time_busy = False

  def _doorbelt_ok(self):
    """Live and Learn read the CAN bus only with the car on (openpilot started), in Park and standing still."""
    if not self.started:
      return "Turn the car on (in Park) first."
    if not techstream_parked(self):
      return "Put it in Park and stand still."
    return None

  def doorbelt(self, req: dict) -> dict:
    """The tablet's Doors & belts screen (doorbelt.py). op "status": which switches are known, the last drives and
    changes (read from the logs after each drive); "live": every switch now (car on, in Park - the bus is read only
    while the screen asks); "begin" / "start" / "done" / "skip" / "save" / "cancel": Learn, one switch at a time."""
    w = getattr(self, "_doorbelt_w", None)
    if w is None:
      w = self._doorbelt_w = doorbelt.CanWatch(ok=self._doorbelt_ok)
    op = str(req.get("op") or "status")
    item = str(req.get("item") or "")
    try:
      if op == "status":
        return {"ok": True, "carOn": bool(self.started), **doorbelt.status(), **doorbelt.history()}
      if op == "live":
        return w.live()
      if op == "begin":
        return w.begin()
      if op in ("start", "done", "skip"):
        return getattr(w, op)(item)
      if op == "save":
        return w.save()
      if op == "cancel":
        return w.cancel()
    except OSError as e:
      return {"ok": False, "error": str(e)[:200]}
    return {"ok": False, "error": "unknown doors & belts request"}

  def fob_action(self, req: dict) -> dict:
    """The tablet's Key fob screen (fob.py). op "status" (default): switch, learned fobs, what the radio is doing, the
    last presses; "set" {"on"}; "learn": the next fob pressed twice in 60 s is added; "forget" {"id"}; "history"."""
    w = getattr(self, "fob", None)
    if w is None:
      return {"ok": False, "error": "the key fob listener isn't running"}
    op = str(req.get("op") or "status")
    try:
      if op == "status":
        return w.status()
      if op == "set":
        return w.set_on(bool(req.get("on")))
      if op == "learn":
        return w.learn()
      if op == "forget":
        return w.forget(str(req.get("id") or ""))
      if op == "history":
        return {"ok": True, "events": w.history()}
    except OSError as e:
      return {"ok": False, "error": str(e)[:200]}
    return {"ok": False, "error": "unknown key fob request"}

  def hub_power_action(self, req: dict) -> dict:
    """The tablet's Power management screen. The hub (hub_power.py): op "status" (default) or "set" {"on"?,
    "delay_min"?}. The comma's own Parked Power (Galaxy's, OffroadPowerPreferences through its PowerOwner - same
    rules: only parked, compare-and-set): op "comma_set" {"enabled"? bool, "hours"? 1-30, "volts"? 11.8-12.5}.
    Every answer carries both: the hub's status plus "comma"."""
    hp = getattr(self, "hubpower", None)
    if hp is None:
      return {"ok": False, "error": "USB hub power isn't running"}
    op = str(req.get("op") or "status")
    try:
      if op == "set":
        st = hp.set_config(on=req.get("on"), delay_min=req.get("delay_min"))
      elif op == "comma_set":
        err = self._comma_power_set(req)
        st = hp.status(time.monotonic())
        if err:
          st = {**st, "ok": False, "error": err}
      else:
        st = hp.status(time.monotonic())
    except OSError as e:
      return {"ok": False, "error": str(e)[:200]}
    return {**st, "comma": self._comma_power()}

  def _power_owner(self):
    from openpilot.starpilot.ui.power_owner import PowerOwner
    return PowerOwner(self.params, lambda: not self.started)

  def _comma_power(self) -> dict:
    """Parked Power as Galaxy shows it: saved values, whether they apply (On) or stock does (30 h, 11.8 V)."""
    from openpilot.starpilot.power.offroad_preferences import PowerPolicy, read_saved
    saved = read_saved(self.params)
    p, stock = saved.policy, PowerPolicy()
    return {"enabled": bool(saved.valid and p.enabled), "valid": saved.valid and saved.readable,
            "hours": p.delay_hours, "volts": p.cutoff_tenths / 10.0,
            "applied_hours": p.delay_hours if saved.valid and p.enabled else stock.delay_hours,
            "applied_volts": (p.cutoff_tenths if saved.valid and p.enabled else stock.cutoff_tenths) / 10.0,
            "editable": not self.started, "min_hours": 1, "max_hours": 30, "min_volts": 11.8, "max_volts": 12.5}

  def _comma_power_set(self, req: dict) -> str | None:
    from openpilot.starpilot.power.offroad_preferences import read_saved
    from openpilot.starpilot.ui.feature_settings_state import FeatureSettingsRequest
    from openpilot.starpilot.ui.power_owner import ENABLED, HOURS, VOLTS
    if self.started:
      return "Parked Power changes with the car parked (openpilot offroad)."
    owner = self._power_owner()
    asks = []
    if req.get("enabled") is not None:
      asks.append((ENABLED, "Custom limits" if req.get("enabled") else "Stock"))   # Galaxy's "On" (upstream, Nov 17)
    if req.get("hours") is not None:
      asks.append((HOURS, f"{max(1, min(30, int(round(float(req['hours'])))))} h"))
    if req.get("volts") is not None:
      asks.append((VOLTS, f"{max(11.8, min(12.5, round(float(req['volts']), 1))):.1f} V"))
    for key, value in asks:
      saved = read_saved(self.params)
      if not owner.apply(FeatureSettingsRequest(key=key, expected=saved.raw, value=value, confirmation=True)):
        return "The comma didn't take that Parked Power change."
    return None

  def comma_cutoff_tenths(self) -> int:
    """The low-voltage cutoff the comma is using right now (Parked Power On, else stock 11.8 V)."""
    from openpilot.starpilot.power.offroad_preferences import effective, read_saved
    return effective(read_saved(self.params)).cutoff_tenths

  def hub_powered(self) -> bool:
    """False while hub_power.py has the USB port off (the fob's radio dongle and the Pico are on the hub)."""
    hp = getattr(self, "hubpower", None)
    return hp is None or not hp.cut

  def lock_state(self) -> dict:
    """The doors' real lock state (card writes LOCKS on a change, door_locks.py): {"doors": {driver, passenger, slide_1,
    slide_2, back: "locked" / "unlocked" / None}, "live": openpilot started (car on: read every 2 s), "time"}. One stat()
    when nothing changed."""
    try:
      m = os.stat(LOCKS).st_mtime_ns
    except OSError:
      return {"doors": None, "live": self.started}
    if m != self._locks["mtime"]:
      try:
        with open(LOCKS) as f:
          r = json.load(f)
        self._locks = {"mtime": m, "doors": r.get("doors"), "time": r.get("time")}
      except (OSError, ValueError):
        pass
    return {"doors": self._locks["doors"], "live": self.started, "time": self._locks.get("time")}

  def _door(self, req: dict) -> dict:
    """The tablet's / phone's Lock / Unlock: card hands it to the Toyota controller, which runs the door active test
    (door_locks.py) over the normal link - nothing paused, so no cruise fault. sound: "horn" (default), "none", "buzzer".
    Only in Park and standing still; Panda safety checks stationary + no gas again. Waits up to 3 s for card's answer.
    beeps (optional, StarLock's horn pattern): [beeps 1-5, ms on 30-1000, ms between 50-1000] - a short list, so the
    Bluetooth request still fits one packet."""
    cmd, sound = str(req.get("cmd", "")), str(req.get("sound") or "horn")
    if cmd not in ("lock", "unlock") or sound not in ("buzzer", "horn", "none"):
      return {"ok": False, "error": "bad door command"}
    pattern = ""
    beeps = req.get("beeps")
    if beeps is not None and sound != "none":
      try:
        n, on_ms, gap_ms = beeps
        n, on, gap = int(n), round(float(on_ms) / 10), round(float(gap_ms) / 10)
      except (TypeError, ValueError):
        return {"ok": False, "error": "bad horn pattern"}
      if not (1 <= n <= 5 and 3 <= on <= 100 and 5 <= gap <= 100):
        return {"ok": False, "error": "bad horn pattern"}
      pattern = f" {n}x{on}x{gap}"
    if not self.started:
      return {"ok": False, "error": "Lock / unlock works while openpilot is on (car on, in Park)."}
    return self._ask_card(f"{cmd} {sound}{pattern}", "the door button")

  def _wipe(self, req: dict) -> dict:
    """One wipe (fork patch 97): card hands it to the Toyota controller, which turns the Main Body module's wiper output
    on for 0.3 s - the motor finishes the wipe and parks the blade by itself. wiper: "front" (Lo, default), "fast"
    (front Hi) or "rear"; seconds (optional, 0.3 - 10): held that long, the wipers keep going at that speed. In Park or
    driving, whenever openpilot is on. Waits up to 3 s for card's answer (it comes as the wipers start)."""
    wiper = str(req.get("wiper") or "front")
    if wiper not in ("front", "fast", "rear"):
      return {"ok": False, "error": "bad wiper"}
    held = ""
    if req.get("seconds") is not None:
      try:
        seconds = float(req["seconds"])
      except (TypeError, ValueError):
        return {"ok": False, "error": "bad seconds"}
      if not 0.3 <= seconds <= 10:
        return {"ok": False, "error": "bad seconds"}
      held = f" {seconds:g}"
    if not self.started:
      return {"ok": False, "error": "The wipers work while openpilot is on (car on)."}
    return self._ask_card(f"wipe {wiper}{held}", "the wipers")

  def _ask_card(self, text: str, needs: str) -> dict:
    """Hands a door / wiper request to card (DOOR_REQUEST) and waits up to 3 s for its answer (DOOR_RESULT)."""
    t0 = time.time()  # noqa: TID251  compared with card's wall-clock answer
    try:
      with open(DOOR_REQUEST + ".tmp", "w") as f:
        f.write(text)
      os.replace(DOOR_REQUEST + ".tmp", DOOR_REQUEST)
    except OSError as e:
      return {"ok": False, "error": f"couldn't ask openpilot: {e}"}
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
      time.sleep(0.1)
      try:
        with open(DOOR_RESULT) as f:
          r = json.load(f)
      except (OSError, ValueError):
        continue
      if float(r.get("time", 0)) >= t0 - 0.05:
        result = str(r.get("result", ""))
        ok = result.endswith(": confirmed")       # the car's own body module said it did it
        return {"ok": ok, "result": result, **({} if ok else {"error": result})}
    try:
      os.unlink(DOOR_REQUEST)
    except OSError:
      pass
    return {"ok": False, "error": f"openpilot didn't take it (needs the comma update with {needs})"}

  def control(self, req: dict) -> dict:
    """Allow-listed writes. Returns a JSON-able ack."""
    act = req.get("action")
    try:
      if act == "param":
        key, val, mem = req.get("key"), req.get("value"), bool(req.get("memory", False))
        allowed = CONTROL_WRITE_MEMORY if mem else CONTROL_WRITE_PERSISTENT
        if key not in allowed:
          return {"ok": False, "error": f"{key} not writable"}
        p = self.params_mem if mem else self.params
        if not mem and key not in self._keys():
          return {"ok": False, "error": f"{key} is not a StarPilot 7 setting"}
        if not mem:
          if key in RESTART_PARAMS and self._steering():
            return {"ok": False, "error": f"disengage to change {key}"}
          if key in OFFROAD_ONLY_PARAMS and self.started:
            return {"ok": False, "error": f"{key} can only be changed while offroad"}
          if self.ops._locked(key):
            return {"ok": False, "error": f"{key} is locked"}
        if val is None or val == "":
          p.remove(key)
        else:
          put_typed(p, key, val)
        # side effects the on-device panels apply (toggles.py / developer.py / network.py)
        if not mem:
          if key == "JoystickDebugMode":
            self.params.put_bool("LongitudinalManeuverMode", False)
          if key == "SafeMode" and val:
            self.params.put_bool("ExperimentalMode", False)
            self.params.put_int("LongitudinalPersonality", 2)  # relaxed
          if key in RESTART_PARAMS:
            self.params.put_bool("OnroadCycleRequested", True)
          if key in ("GsmRoaming", "GsmMetered", "GsmApn"):
            self.ops.gsm_apply()
          if key == "UpdaterTargetBranch":
            self.ops.update_check()
        return {"ok": True, "key": key, "value": val}
      # ---- Device panel ----
      if act == "reset_calibration":
        if self._steering():
          return {"ok": False, "error": "Disengage to Reset Calibration"}
        for k in ("CalibrationParams", "LiveTorqueParameters", "LiveParameters", "LiveParametersV2", "LiveDelay"):
          if k in self._keys():
            self.params.remove(k)
        self.params.put_bool("OnroadCycleRequested", True)
        self.ops_info_dirty()
        return {"ok": True}
      if act == "reset_dm":
        if self._steering():
          return {"ok": False, "error": "Disengage to Reset Driver Monitoring"}
        for k in ("IsRhdDetected", "IsRHD", "IsRHDOverride"):
          if k in self._keys():
            self.params.remove(k)
        self.params.put_bool("OnroadCycleRequested", True)
        return {"ok": True}
      if act == "reboot":
        # HARDWARE.reboot() is immediate (no manager deferral), so only while the car is off / the comma is offroad
        if self.started or self._onroad():
          return {"ok": False, "error": "Reboot is available while the car is off."}
        try:
          from openpilot.common.hardware import HARDWARE
          threading.Timer(1.0, HARDWARE.reboot).start()
        except Exception:
          self.params.put_bool("DoReboot", True)
        return {"ok": True, "rebooting": True}
      if act == "power_off":
        if self._steering():
          return {"ok": False, "error": "Disengage to Power Off"}
        if self.openpilot_down:  # the manager reads DoShutdown; with openpilot stopped nobody would
          from openpilot.common.hardware import HARDWARE
          threading.Timer(1.0, HARDWARE.shutdown).start()
        else:
          self.params.put_bool("DoShutdown", True)
        return {"ok": True, "shutdown": True}
      if act == "galaxy_pair":
        r = self.ops.galaxy_pair(req.get("password", ""))
        self.ops_info_dirty()
        return r
      if act == "galaxy_unpair":
        r = self.ops.galaxy_unpair()
        self.ops_info_dirty()
        return r
      if act == "galaxy_url":
        return {"ok": bool(self.ops._galaxy_url()), "url": self.ops._galaxy_url(), "error": "Galaxy is not paired yet."}
      if act == "comma_pair_url":
        return self.ops.comma_pair_url()
      # ---- Developer panel ----
      if act == "ssh_add":
        r = self.ops.ssh_add(req.get("username", ""))
        self.ops_info_dirty()
        return r
      if act == "ssh_remove":
        r = self.ops.ssh_remove()
        self.ops_info_dirty()
        return r
      # ---- Network panel ----
      if act == "wifi_status":
        return self.ops.wifi_status()
      if act == "wifi_scan":
        return self.ops.wifi_scan(bool(req.get("rescan", False)))
      if act == "wifi_connect":
        return self.ops.wifi_connect(req.get("ssid", ""), req.get("password", ""), bool(req.get("hidden", False)))
      if act == "wifi_forget":
        return self.ops.wifi_forget(req.get("ssid", ""))
      if act == "wifi_metered":
        return self.ops.wifi_metered(req.get("mode", "unknown"))
      if act == "tether":
        return self.ops.tether(bool(req.get("on", False)))
      if act == "tether_password":
        return self.ops.tether_password(req.get("password"))
      # ---- Software panel ----
      if act == "software_status":   # 7.0 fast update for the tablet's Software page
        return self.ops.software_status()
      if act == "software_fast":
        if self.started or self._onroad():
          return {"ok": False, "error": "Updates are installed while the car is off."}
        return self.ops.software_fast()
      if act == "autolock":
        return self.autolock_settings(req.get("set"))
      if act == "autolock_rssi":
        return {"ok": True, "dbm": self.phone_signal.latest()}
      if act == "offline":  # {"on": bool} or {} for its state: the comma's internet off except GitHub + Mapbox (offline.py)
        return self.offline(req.get("on"))
      if act == "offline_door":  # {"close": true} / {"autoClose": bool}: the model / sound download door (offline.py)
        return self.offline_door(req)
      if act == "doorbelt":  # {"op": ...}: the doors & belts screen - history, live (in Park) and Learn (doorbelt.py)
        return self.doorbelt(req)
      if act == "fob":  # {"op": ...}: the key fob screen - switch, learn / forget fobs, presses heard (fob.py)
        return self.fob_action(req)
      if act == "hub_power":  # {"op": "status" | "set", "on"?, "delay_min"?}: hub off after the car (hub_power.py)
        return self.hub_power_action(req)
      if act == "locks":  # the doors' real lock state (door_locks.py via card)
        return {"ok": True, **self.lock_state()}
      if act == "window":  # {"hold": bool} every 250 ms while held: StarLock's hold-to-close (relay 3, car off)
        return self.window_close(bool(req.get("hold")))
      if act == "update_check":
        return self.ops.update_check()
      if act == "update_download":
        if self.started:
          return {"ok": False, "error": "Updates are only downloaded while the car is off."}
        return self.ops.update_download()
      if act == "update_install":
        if self.started or self._onroad():   # the manager reboots at once: never while driving
          return {"ok": False, "error": "Updates are installed while the car is off."}
        self.params.put_bool("DoReboot", True)
        return {"ok": True, "rebooting": True}
      if act == "error_log":
        return self.ops.error_log()
      if act == "exp_toggle":
        # mirrors selfdrive/ui/onroad/exp_button.py
        # same guard as the mici home-screen long-press: SafeMode blocks it; no confirmation gate
        if self.params.get_bool("SafeMode"):
          return {"ok": False, "error": "experimental mode blocked by SafeMode"}
        cur = self.params.get_bool("ExperimentalMode")
        self.params.put_bool("ExperimentalMode", not cur)
        return {"ok": True, "ExperimentalMode": not cur}
      # ---- the tablet's navigation map (nav_link.py) ----
      if act == "nav_state":
        return self.nav.state(req.get("routeKey"), req.get("detailKey"))
      if act == "nav_set":  # a place picked in the tablet's search
        try:
          lat, lon = float(req.get("latitude")), float(req.get("longitude"))
        except (TypeError, ValueError):
          return {"ok": False, "error": "latitude / longitude missing"}
        if not (math.isfinite(lat) and math.isfinite(lon)):
          return {"ok": False, "error": "latitude / longitude missing"}
        return self.nav.set_destination(str(req.get("name") or ""), str(req.get("address") or ""), lat, lon)
      if act == "nav_list":  # StarPilot's favourites and recent destinations for the tablet's search
        return self.nav.lists()
      if act == "nav_cancel":
        self.params_mem.remove("NavInstructionCollapsed")
        return self.nav.cancel()
      if act == "nav_route":
        return self.nav.select_route(req.get("index"))
      if act == "nav_search":
        return self.nav.search(req.get("query"), req.get("searchId"), req.get("clientId"), req.get("latitude"), req.get("longitude"))
      if act == "nav_favorite":
        return self.nav.favorite(req.get("name"), req.get("address"), req.get("latitude"), req.get("longitude"), req.get("label"))
      if act == "nav_unfavorite":
        return self.nav.unfavorite(req.get("id"))
      if act == "nav_label":
        return self.nav.label(req.get("id"), req.get("label"))
      if act == "nav_relay":  # {port}: the tablet relays Mapbox requests for a comma without internet (navigation/relay.py)
        return self.nav.relay(req.get("_peer"), req.get("port"))
      if act == "nav_tiles":
        return self.nav.tiles_used(req.get("count"))
      if act == "nav_google":  # Galaxy's Google map / routes / places (nav_link.google)
        return self.nav.google(req.get("op", "status"), req.get("set"), req.get("key"))
      if act == "nav_share_parse":  # a link shared to StarView, read with upstream's share rules
        return self.nav.share_parse(req.get("text"))
      if act == "nav_pick":
        return self.nav.pick(req.get("id"), req.get("searchId"))
      if act == "nav_preview":  # the routes to a place before it becomes the destination (nav_link.preview)
        # "id" is the tablet's request number: a Mapbox place comes as "placeId"
        place = {k: req.get(k) for k in ("name", "address", "latitude", "longitude", "searchId") if req.get(k) is not None}
        if isinstance(req.get("placeId"), str) and req["placeId"]:
          place["id"] = req["placeId"]
        return self.nav.preview(place, req.get("origin"))
      if act == "nav_go":
        return self.nav.go(req.get("previewId"), req.get("index", 0))
      if act == "nav_category":
        return self.nav.category(req.get("category"), req.get("latitude"), req.get("longitude"), req.get("route"))
      if act == "nav_options":
        return self.nav.options(req.get("options"))
      if act == "nudge_set":  # {"pct": 30-150}: steering nudge strength for lane changes, % of the car's own (nudge.py)
        from openpilot.starpilot.system.starview import nudge
        try:
          return {"ok": True, "pct": nudge.write(req.get("pct")) or 100}
        except (TypeError, ValueError) as e:
          return {"ok": False, "error": str(e)}
      if act == "advice":  # {"cap", "follow", "offset", "why"} or {}: gentler driving from the tablet's New ideas (advice.py)
        from openpilot.starpilot.system.starview import advice
        try:
          return {"ok": True, "advice": advice.write({k: req.get(k) for k in ("cap", "follow", "offset", "why") if req.get(k) is not None})}
        except OSError as e:
          return {"ok": False, "error": str(e)}
      if act == "turn_intent":  # {"side": "left"/"right"/"none"/null}: is there a street to turn into on that side (blinker_turn.py)
        from openpilot.starpilot.system.starview import blinker_turn
        try:
          return {"ok": True, "side": blinker_turn.write(req.get("side"))}
        except (OSError, ValueError) as e:
          return {"ok": False, "error": str(e)}
      if act == "rtk_rtcm":  # {"b64": RTCM3 bytes}: corrections the tablet fetched from the NTRIP caster, for rtk.py
        import base64
        b64 = req.get("b64")
        if not isinstance(b64, str) or len(b64) > 64 * 1024:
          return {"ok": False, "error": "bad corrections"}
        try:
          data = base64.b64decode(b64, validate=True)
        except ValueError:
          return {"ok": False, "error": "bad corrections"}
        return self.rtk.feed_rtcm(data)
      if act == "rtk_action":  # {"op": hot|warm|cold|realign|factory|save|speed_on|speed_off}: the tablet's RTK tools
        return self.rtk.action(req.get("op"), moving=self._car_moving())
      if act == "tablet_saver":  # {"on": bool, "force"?: bool} / {"status": true}: quiet the tablet over adb (tablet_saver.py)
        if req.get("status"):
          return self.saver.status()
        return self.saver.set(bool(req.get("on", False)), force=bool(req.get("force", False)))
      if act == "tablet_mode":  # {"on": bool} -- comma screen off while this tablet shows the road view
        self.tablet_mode = bool(req.get("on", True))
        self._flag_t = 0.0
        return {"ok": True, "tablet_mode": self.tablet_mode}
      if act == "blink":  # {"side": "left" | "right" | "off", "why"?: "turn" | "lane" | "exit"} - every 250 ms while held
        side = str(req.get("side", "off"))
        if self._replaying():   # a replayed drive's blinker requests never reach the relay box (or desire_helper)
          return {"ok": True, "signal": True, "replay": True, "side": side}
        held = self._blink_held_t
        if held is not None:
          # the replay just ended and the tablet still holds a blinker it asked for on the replayed drive: not passed on
          # until it lets go ("off") or stops asking for 2 s
          now = time.monotonic()
          if side != "off" and now - held < 2.0:
            self._blink_held_t = now
            return {"ok": True, "signal": False, "replay": True, "side": side}
          self._blink_held_t = None
        return self.blinker.set(side, str(req.get("why") or ""))
      if act in ("replay_list", "replay_start", "replay_control"):
        return self.replay_action(act, req)
      if act == "drive_state":  # "default" | "onroad" | "offroad"  (same as Galaxy / settings Force drive state)
        mode = req.get("mode", "default")
        # switching onroad/offroad starts or stops openpilot: never while engaged or while Always On Lateral steers (it
        # steers with openpilot disengaged). Otherwise allowed while driving: going offroad on the move just stops
        # openpilot, and the car is already driven by hand
        if self.engaged:
          return {"ok": False, "error": "Disengage to change the drive state."}
        if self._aol_steering():
          return {"ok": False, "error": "Always On Lateral is steering: turn it off to change the drive state."}
        return drive_state_request(self.params, {"default": "auto"}.get(mode, mode))
      if act == "slc_action":
        return self._slc_action(req)
      if act == "door":
        return self._door(req)
      if act == "wipe":
        return self._wipe(req)
      if act == "auto_wipers":   # {"op": "status" | "set", mode?, sens?, rear?, stopSlow?, hwyFast?, max?, tap?}
        return self._auto_wipers(req)
      if act == "bookmark_logs":  # {"times": [unix ms], "short": [some of them]}: the log pieces around each bookmark (bookmark_logs.py)
        if self.started:
          return {"ok": False, "carOn": True, "error": "The logs come once the car is off."}
        return bookmark_logs.find(req.get("times"), short=req.get("short"))
      if act == "ui_export":  # {"op": pieces | start | status | cancel | clear | allow_record | arm}: videos with the comma's screen
        return self._ui_export(req)
      if act == "pair_link":  # the pairing link, for the tablet's "show the code to pair a phone" (comma_pair.py)
        if not req.get("_keyed"):   # a tablet that proved the key: never handed out on the bare USB link
          return {"ok": False, "error": "Pair this tablet with the comma's code first."}
        return {"ok": True, "uri": comma_pair.uri(self.params)}
      return {"ok": False, "error": f"unknown action {act}"}
    except Exception as e:
      cloudlog.exception("starview: control")
      return {"ok": False, "error": str(e)}

  # ---- client registry ----
  def add_data(self, c):
    with self.lock:
      self.data_clients.add(c)
    self.recompute_wanted()

  def remove_data(self, c):
    with self.lock:
      self.data_clients.discard(c)
    self.recompute_wanted()

  def add_video(self, c):
    with self.lock:
      self.video_clients[c.cam].add(c)
    self.recompute_wanted()
    self.request_keyframe()

  def remove_video(self, c):
    with self.lock:
      self.video_clients[c.cam].discard(c)
    self.recompute_wanted()

  def status(self):
    with self.lock:
      return {
        "uptime_s": round(time.monotonic() - self.t_start, 1),
        "cpu_pct_one_core": round(self.cpu_pct, 2),
        "cpu_pct_of_device": round(self.cpu_pct / (os.cpu_count() or 1), 2),
        "live_streaming": self.live,
        "drive_hold": self.drive_hold,
        "enc_stall_s": round(self.enc_stall_s),
        "enc_fix": ({"state": self.enc_fix.state, "restarts": self.enc_fix.restarts, "crashes": self.enc_fix.crashes,
                     "live_off_drive": self.enc_fix.live_off_drive} if getattr(self, "enc_fix", None) else None),
        "enc_ok_for_s": round(time.monotonic() - self._enc_ok_since) if self._enc_ok_since is not None else 0,
        "data_clients": [{"peer": c.peer, "sent": c.sent, "dropped": c.dropped, "queued": c.q.qsize(),
                          "rates": c.rates} for c in self.data_clients],
        "video_clients": {cam: [{"sent": c.sent, "dropped": c.dropped, "need_key": c.need_key} for c in cs]
                          for cam, cs in self.video_clients.items() if cs},
        "subscribed": sorted(self.socks),
        "replay": self.replay.status() if getattr(self, "replay", None) is not None else None,
        "rates": {k: {"hz": round(v[0], 1), "kBps": round(v[1] / 1000, 1)} for k, v in self.rates_out.items()},
        "totals": {k: dict(v) for k, v in self.stats.items()},
      }


# ------------------------------------------------------------------------------------------ http
def hello(hub: Hub):
  meta = {}
  try:
    if get_build_metadata:
      bm = get_build_metadata()
      meta = {"version": bm.openpilot.version, "branch": bm.channel, "commit": bm.openpilot.git_commit[:8]}
  except Exception:
    pass
  p = hub.params
  try:
    dongle = p.get("DongleId") or ""
  except Exception:
    dongle = ""
  return {
    "type": "hello", "proto": 2, "port": PORT, "dongleId": dongle, **meta,
    "t_ns": time.monotonic_ns(), "unix_ns": time.time_ns(),
    "services": compat.tablet_services(),
    "defaults": DEFAULT_RATES,
    "video": {cam: f"/video/{cam}" for cam in VIDEO_CAMS},
    "video_header": "<IQQIHH frameId,timestampEof,unixTimestampNanos,flags(bit0=key),width,height",
  }


async def _action(ws, hub, c, req):
  if req.get("action") == "nav_relay":
    req["_peer"] = c.peer        # the tablet's address on the link
  if req.get("action") == "pair_link":
    req["_keyed"] = bool(getattr(c, "keyed", False))
  try:
    ack = await asyncio.get_running_loop().run_in_executor(None, hub.control, req)
    ack.update(type="ack", id=req.get("id"))
    await ws.send_str(json.dumps(ack))
  except Exception as e:
    cloudlog.warning(f"starview: action {req.get('action')}: {e}")
  if req.get("action") in ("nav_state", "nav_list", "nav_search", "nav_category", "nav_tiles", "nav_relay", "software_status",
                           "nav_share_parse", "bookmark_logs", "ui_export", "pair_link") or (
                             req.get("action") == "nav_google" and req.get("op", "status") != "set"):
    return   # reads only: no params resend (the map asks every 2 s, the search on every keystroke)
  hub.invalidate_params_snapshot()
  c.force_params = True


async def ws_data(request):
  require_paired(request)
  hub: Hub = request.app["hub"]
  ws = web.WebSocketResponse(max_msg_size=0, heartbeat=10, compress=False)
  await ws.prepare(request)
  c = DataClient(ws, asyncio.get_running_loop())
  c.peer = request.remote
  c.keyed = pairing.session_valid(request.remote or "", _request_session(request))   # proved the pairing key
  await ws.send_str(json.dumps(hello(hub)))
  hub.add_data(c)
  cloudlog.info(f"starview: data client {c.peer} connected")

  async def sender():
    while True:
      frame = await c.q.get()
      await ws.send_bytes(frame)

  async def params_pusher():
    """Once a second; at once when the status border's pulse (border_cues.py: \"i\" edge) or the model confidence's colour
    changes, and twice a second at most while its value moves (confidence.py: conf). Those live fields are laid over the
    cached snapshot (hub.live_info), so a push between the once-a-second builds costs no param reads."""
    last, last_t, shown, conf_t = None, -1e9, None, -1e9
    while True:
      try:
        now = time.monotonic()
        live = hub.live_info() if hasattr(hub, "live_info") else {"edge": border_cues.NONE, "confLv": confidence.NONE, "conf": None}
        key = (live["edge"], live["confLv"], _wip_key(live.get("wip")))
        a, b = live["conf"], shown["conf"] if shown is not None else None
        moved = (a != b and (a is None or b is None or abs(a - b) >= 0.02)) and now - conf_t >= 0.5
        if (shown is None or key != (shown["edge"], shown["confLv"], _wip_key(shown.get("wip"))) or moved or
            c.force_params or now - last_t >= 1.0):
          if now - last_t >= 1.0 or c.force_params:
            last_t = now
          shown, conf_t = live, now
          snap = await asyncio.get_running_loop().run_in_executor(None, hub.params_snapshot)
          if isinstance(snap.get("i"), dict):
            snap = dict(snap, i=dict(snap["i"], **live))
          js = json.dumps(snap, default=str)
          if js != last or c.force_params:
            c.force_params = False
            last = js
            await ws.send_str(js)
      except Exception as e:
        cloudlog.warning(f"starview: params push: {e}")
        await asyncio.sleep(1.0)
      await asyncio.sleep(0.1)

  async def rtk_pusher():
    """The RTK receiver's fix 10x a second (the params snapshot has it once a second): the tablet's lane position."""
    rtk = getattr(hub, "rtk", None)
    if rtk is None:
      return
    last = None
    while True:
      try:
        fix = rtk.fast()
        if fix is not None and fix["seq"] != last:
          last = fix["seq"]
          await ws.send_str(json.dumps(fix))
      except Exception as e:
        cloudlog.warning(f"starview: rtk push: {e}")
        await asyncio.sleep(1.0)
      await asyncio.sleep(0.1)

  task = asyncio.create_task(sender())
  ptask = asyncio.create_task(params_pusher())
  rtask = asyncio.create_task(rtk_pusher())
  try:
    async for msg in ws:
      if msg.type == web.WSMsgType.TEXT:
        try:
          req = json.loads(msg.data)
        except Exception:
          continue
        if "subscribe" in req and isinstance(req["subscribe"], dict):
          new = {}
          for k, v in req["subscribe"].items():
            if compat.known(k) and isinstance(v, (int, float)) and v >= 0:
              new[k] = float(v)
          c.rates = new
          hub.recompute_wanted()
          await ws.send_str(json.dumps({"type": "subscribed", "services": c.rates}))
        elif "ping" in req:
          await ws.send_str(json.dumps({"pong": req["ping"], "t_ns": time.monotonic_ns(), "unix_ns": time.time_ns()}))
        elif "action" in req:
          if req.get("action") == "blink":    # 4x a second while held, cheap: never queued behind a slow action
            ack = hub.control(req)
            ack.update(type="ack", id=req.get("id"))
            await ws.send_str(json.dumps(ack))
          else:
            # Wi-Fi scans / connects take up to a minute: answered when done, the socket keeps going meanwhile
            _background(_action(ws, hub, c, req))
        elif req.get("get") == "params":
          c.force_params = True
      elif msg.type in (web.WSMsgType.ERROR, web.WSMsgType.CLOSE):
        break
  finally:
    task.cancel()
    ptask.cancel()
    rtask.cancel()
    hub.remove_data(c)
    cloudlog.info(f"starview: data client {c.peer} gone (sent={c.sent} dropped={c.dropped})")
  return ws


async def ws_video(request):
  require_paired(request)
  hub: Hub = request.app["hub"]
  cam = request.match_info["cam"]
  if cam not in VIDEO_CAMS:
    raise web.HTTPNotFound(text=f"unknown camera {cam}; use one of {list(VIDEO_CAMS)}")
  ws = web.WebSocketResponse(max_msg_size=0, heartbeat=10, compress=False)
  await ws.prepare(request)
  c = VideoClient(ws, cam)
  c.hevc = request.query.get("hevc") == "1"     # 2.45.1+: decodes HEVC (drive replay sends the full-size recording)
  hub.add_video(c)
  cloudlog.info(f"starview: video[{cam}] client {request.remote} connected")

  async def sender():
    while True:
      frame = await c.q.get()
      await ws.send_bytes(frame)
      c.sent += 1

  task = asyncio.create_task(sender())
  try:
    async for msg in ws:
      if msg.type == web.WSMsgType.TEXT and "keyframe" in msg.data:
        c.need_key = True
        hub.request_keyframe()
      elif msg.type in (web.WSMsgType.ERROR, web.WSMsgType.CLOSE):
        break
  finally:
    task.cancel()
    hub.remove_video(c)
    cloudlog.info(f"starview: video[{cam}] client {request.remote} gone (sent={c.sent} dropped={c.dropped})")
  return ws


# ------------------------------------------------------------------------------------------ access
# Every endpoint except UDP discovery, /regulatory, /hello and /auth needs one of: this device itself, a tablet on the
# USB tether (until "usb needs key" is switched on in the comma's StarView settings), or a tablet paired by scanning
# the QR code there. A paired tablet never sends the key: it gets a session pass from /hello + /auth (pairing.py) and
# sends that (header X-StarView-Session, or ?s= from the terminal WebView). Only from private / link-local addresses.
# Ethernet links are not trusted like the tether. STARVIEW_TERM_ANY=1 (debug only) accepts any peer.
TERM_ANY = os.getenv("STARVIEW_TERM_ANY", "0") == "1"


def _usb_subnets():
  return pairing.usb_subnets()


def _request_session(request) -> str:
  return request.headers.get(pairing.SESSION_HEADER, "") or request.query.get(pairing.SESSION_QUERY, "")


def term_allowed(request) -> bool:
  return TERM_ANY or pairing.is_authorized(request.remote or "", _request_session(request))


def require_paired(request):
  if not term_allowed(request):
    raise web.HTTPUnauthorized(text=json.dumps({"error": "pairing required",
                                                "hint": "scan the StarView QR code in the comma's settings"}),
                               content_type="application/json")


def _require_local(request) -> str:
  remote = request.remote or ""
  if not pairing.is_local_peer(remote):
    raise web.HTTPForbidden(text="StarView pairing works on the comma's own networks only")
  return remote


async def http_hello(request):
  remote = _require_local(request)
  r = pairing.challenge(remote, request.app["hub"].ops.dongle_id(), request.query.get("n"))
  if r is None:
    raise web.HTTPBadRequest(text="n: 32-128 lowercase hex characters")
  return web.json_response(r)


async def http_auth(request):
  remote = _require_local(request)
  try:
    j = await request.json()
  except Exception:
    raise web.HTTPBadRequest(text="JSON body expected") from None
  if not isinstance(j, dict):
    raise web.HTTPBadRequest(text="JSON object expected")
  token = pairing.open_session(remote, request.app["hub"].ops.dongle_id(), j.get("sn"), j.get("cn"), j.get("proof"))
  if token is None:
    cloudlog.warning(f"starview: pairing proof refused from {remote}")
    raise web.HTTPUnauthorized(text=json.dumps({"error": "pairing required",
                                                "hint": "scan the StarView QR code in the comma's settings"}),
                               content_type="application/json")
  return web.json_response({"session": token, "expires_s": int(pairing.SESSION_TTL_S)})


# ------------------------------------------------------------------------------------------ terminal
# WS /term: a login shell in a pty (binary frames both ways; text {"resize":[cols,rows]}).  Full shell access; same
# access rule as every other endpoint (see above).


# Sessions outlive the WebSocket: leaving the tablet app (or a flaky link) only DETACHES; the shell and whatever runs in
# it keep going, and reconnecting with the same ?sid= reattaches and replays the recent screen output.  A session ends
# when its shell exits, on {"kill": true}, or after TERM_IDLE_S detached.
TERM_IDLE_S = 12 * 3600
_BG_TASKS: set = set()


def _background(coro):
  """Fire and forget, but keep a reference until it's done (the loop only holds weak ones)."""
  t = asyncio.ensure_future(coro)
  _BG_TASKS.add(t)
  t.add_done_callback(_BG_TASKS.discard)
  return t

TERM_BUF = 256 * 1024
TERM_PASTE_MAX = 4 * 1024 * 1024
TERM_SESSIONS: dict = {}


class TermSession:
  def __init__(self, sid: str, remote: str):
    self.sid = sid
    self.buf = bytearray()
    self.typed = bytearray()     # what the shell's input had no room for yet
    self.typing = None
    self.ws = None
    self.q = None
    self.pump = None
    self.detached_at = time.monotonic()
    self.alive = True
    env = dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor", LANG="C.UTF-8", STARVIEW="1")
    env.pop("PYTHONPATH", None)
    home = env.get("HOME") or "/home/comma"
    cwd = "/data/openpilot" if os.path.isdir("/data/openpilot") else home
    # NOTE: never pty.fork()/os.fork() here -- forking this multi-threaded daemon from Python wedged it (the parent
    # hung on at-fork hooks and the whole bridge went silent).  subprocess spawns in C, bypassing all of that; the
    # pty comes from openpty() and `setsid --ctty` makes it the shell's controlling terminal (job control, ^C).
    self.fd, slave = pty.openpty()
    self.tty = os.ttyname(slave)
    try:
      fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    except Exception:
      pass
    argv = ["setsid", "--ctty", "/bin/bash", "-l"] if shutil.which("setsid") else ["/bin/bash", "-l"]
    try:
      self.proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, cwd=cwd, env=env, close_fds=True,
                                   start_new_session=(argv[0] != "setsid"))
    except Exception:
      os.close(self.fd)
      os.close(slave)
      raise
    os.close(slave)
    self.pid = self.proc.pid
    fl = fcntl.fcntl(self.fd, fcntl.F_GETFL)
    fcntl.fcntl(self.fd, fcntl.F_SETFL, fl | os.O_NONBLOCK)
    self.loop = asyncio.get_running_loop()
    self.loop.add_reader(self.fd, self._readable)
    cloudlog.info(f"starview: terminal session {sid} for {remote} (pid {self.pid})")

  def _readable(self):
    try:
      data = os.read(self.fd, 65536)
    except BlockingIOError:
      return
    except OSError:
      data = b""
    if data:
      self.buf += data
      if len(self.buf) > TERM_BUF:
        del self.buf[:len(self.buf) - TERM_BUF]
    if self.q is not None:
      self.q.put_nowait(data)
    if not data:
      self.close()

  def attach(self, ws):
    """Take over the session for this socket (an older socket, if any, is dropped) and replay the recent output."""
    if self.pump is not None:
      self.pump.cancel()
    old = self.ws
    self.ws = ws
    self.q = asyncio.Queue()
    snapshot = bytes(self.buf)
    if old is not None and old is not ws:
      _background(old.close(message=b"taken over"))

    async def pump():
      try:
        await ws.send_str(json.dumps({"session": self.sid, "replay": len(snapshot)}))
        if snapshot:
          await ws.send_bytes(snapshot)
        while True:
          data = await self.q.get()
          if not data:
            await ws.close(message=b"shell exited")
            return
          await ws.send_bytes(data)
      except (asyncio.CancelledError, ConnectionResetError):
        pass
      except Exception as e:
        cloudlog.warning(f"starview: terminal pump: {e}")

    self.pump = asyncio.create_task(pump())

  def detach(self, ws):
    if self.ws is ws:
      if self.pump is not None:
        self.pump.cancel()
      self.ws = None
      self.q = None
      self.pump = None
      self.detached_at = time.monotonic()

  def write(self, data: bytes):
    """Keys and pastes. The shell's input holds about 4 KB: the rest of a long paste waits here for room (it was dropped,
    so a pasted script ended in the middle of a line). ^C while a paste waits gives the rest of it up."""
    if data == b"\x03" and self.typed:
      self.typed.clear()
      self._empty_input()                    # it is full: the ^C would have to wait behind what is in there
    elif len(self.typed) + len(data) > TERM_PASTE_MAX:
      return
    self.typed += data
    if self.typing is None:
      self._type()

  def _empty_input(self):
    try:
      tty = os.open(self.tty, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
      try:
        termios.tcflush(tty, termios.TCIFLUSH)
      finally:
        os.close(tty)
    except (OSError, termios.error):
      pass

  def _type(self):
    self.typing = None
    while self.typed and self.alive:
      try:
        n = os.write(self.fd, bytes(self.typed[:4096]))
      except BlockingIOError:
        n = 0
      except OSError:
        self.typed.clear()
        return
      if n <= 0:
        self.typing = self.loop.call_later(.01, self._type)
        return
      del self.typed[:n]

  def resize(self, cols: int, rows: int):
    try:
      fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
      os.kill(self.pid, signal.SIGWINCH)
    except Exception:
      pass

  def close(self):
    if not self.alive:
      return
    self.alive = False
    if self.typing is not None:
      self.typing.cancel()
    TERM_SESSIONS.pop(self.sid, None)
    try:
      self.loop.remove_reader(self.fd)
    except Exception:
      pass
    if self.q is not None:
      self.q.put_nowait(b"")

    def reap():
      for sig in (signal.SIGHUP, signal.SIGKILL):
        if self.proc.poll() is not None:
          break
        try:
          os.killpg(self.pid, sig)  # bash is the session/group leader either way (setsid exec's in place)
        except Exception:
          try:
            self.proc.send_signal(sig)
          except Exception:
            pass
        time.sleep(0.3)
      try:
        self.proc.wait(timeout=1)
      except Exception:
        pass
      try:
        os.close(self.fd)
      except Exception:
        pass
    threading.Thread(target=reap, daemon=True).start()
    cloudlog.info(f"starview: terminal session {self.sid} ended")


async def term_reaper():
  while True:
    await asyncio.sleep(60)
    now = time.monotonic()
    for s in list(TERM_SESSIONS.values()):
      if s.proc.poll() is not None or (s.ws is None and now - s.detached_at > TERM_IDLE_S):
        s.close()


def _tmux_mouse_on() -> bool:
  """tmux's mouse on (the whole tmux server, until it restarts): the tablet's terminal asks for it when a swipe lands in
  tmux, so the swipe scrolls tmux's history instead of doing nothing (comma's ~/.tmux.conf turns the mouse off)."""
  if shutil.which("tmux") is None:
    return False
  try:
    return subprocess.run(["tmux", "set", "-g", "mouse", "on"], capture_output=True, timeout=3).returncode == 0
  except Exception:
    return False


async def ws_term(request):
  if not term_allowed(request):
    raise web.HTTPForbidden(text="terminal: USB link, or Wi-Fi with the key from a USB pairing")
  ws = web.WebSocketResponse(max_msg_size=0, heartbeat=30, compress=False)
  await ws.prepare(request)
  if not getattr(term_reaper, "started", False):
    term_reaper.started = True
    _background(term_reaper())
  sid = "".join(c for c in request.query.get("sid", "") if c.isalnum())[:40] or secrets.token_hex(8)
  sess = TERM_SESSIONS.get(sid)
  if sess is None or not sess.alive or sess.proc.poll() is not None:
    try:
      sess = TermSession(sid, request.remote or "")
    except Exception as e:
      await ws.send_str(json.dumps({"error": f"cannot start shell: {e}"}))
      await ws.close()
      return ws
    TERM_SESSIONS[sid] = sess
  else:
    cloudlog.info(f"starview: terminal session {sid} reattached by {request.remote}")
  sess.attach(ws)
  try:
    async for msg in ws:
      if msg.type == web.WSMsgType.BINARY:
        sess.write(msg.data)
      elif msg.type == web.WSMsgType.TEXT:
        try:
          j = json.loads(msg.data)
          if "resize" in j:
            sess.resize(int(j["resize"][0]), int(j["resize"][1]))
          elif "input" in j:
            sess.write(str(j["input"]).encode())
          elif j.get("tmux_mouse"):
            ok = await asyncio.to_thread(_tmux_mouse_on)
            await ws.send_str(json.dumps({"tmux_mouse": ok}))
          elif j.get("kill"):
            sess.close()
            break
        except Exception:
          pass
      elif msg.type in (web.WSMsgType.ERROR, web.WSMsgType.CLOSE):
        break
  finally:
    sess.detach(ws)
  return ws


# ------------------------------------------------------------------------------------------ files
# Plain HTTP file API for the tablet's Files screen (same USB-link-only guard as the terminal):
#   GET  /fs/list?path=/data            -> {"path", "entries":[{name, dir, size, mtime}]}
#   GET  /fs/walk?path=/data/x          -> {"files":[{rel, size}], "dirs":[rel...]}  (for folder copies, file by file)
#   GET  /fs/get?path=/data/x/f.bin     -> file body (streamed)
#   PUT  /fs/put?path=/data/x/f.bin     -> body written to a temp file, then renamed into place
#   POST /fs/op  {"op":"mkdir"|"rename"|"delete", "path":..., "to":...}
def _fs_guard(request):
  if not term_allowed(request):
    raise web.HTTPForbidden(text="file access: USB link, or Wi-Fi with the key from a USB pairing")


def _fs_path(request, key="path"):
  p = request.query.get(key) or (request.get("_json") or {}).get(key) or ""
  if not p.startswith("/"):
    raise web.HTTPBadRequest(text="absolute path required")
  return os.path.normpath(p)


def _fs_list(path):
  entries = []
  with os.scandir(path) as it:
    for e in it:
      try:
        st = e.stat(follow_symlinks=True)
        entries.append({"name": e.name, "dir": e.is_dir(follow_symlinks=True), "size": st.st_size, "mtime": int(st.st_mtime)})
      except OSError:
        entries.append({"name": e.name, "dir": False, "size": 0, "mtime": 0, "broken": True})
  entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
  return entries


async def fs_list(request):
  _fs_guard(request)
  path = _fs_path(request)
  try:
    entries = await asyncio.get_running_loop().run_in_executor(None, _fs_list, path)
  except FileNotFoundError:
    raise web.HTTPNotFound(text=f"{path} not found") from None
  except PermissionError:
    raise web.HTTPForbidden(text=f"{path}: permission denied") from None
  except NotADirectoryError:
    raise web.HTTPBadRequest(text=f"{path} is not a directory") from None
  try:
    total, _used, free = shutil.disk_usage(path)
  except Exception:
    total = free = 0
  return web.json_response({"path": path, "entries": entries, "free": free, "total": total})


def _fs_walk(path):
  files, dirs = [], []
  for root, ds, fs in os.walk(path):
    rel_root = os.path.relpath(root, path)
    for d in ds:
      dirs.append(os.path.normpath(os.path.join(rel_root, d)))
    for f in fs:
      full = os.path.join(root, f)
      try:
        files.append({"rel": os.path.normpath(os.path.join(rel_root, f)), "size": os.path.getsize(full)})
      except OSError:
        pass
  return {"files": files, "dirs": dirs}


async def fs_walk(request):
  _fs_guard(request)
  path = _fs_path(request)
  if not await asyncio.to_thread(os.path.isdir, path):
    raise web.HTTPBadRequest(text=f"{path} is not a directory")
  return web.json_response(await asyncio.get_running_loop().run_in_executor(None, _fs_walk, path))


async def fs_get(request):
  _fs_guard(request)
  path = _fs_path(request)
  if not await asyncio.to_thread(os.path.isfile, path):
    raise web.HTTPNotFound(text=f"{path} not found")
  return web.FileResponse(path, chunk_size=256 * 1024, headers={"Content-Disposition": f'attachment; filename="{os.path.basename(path)}"'})


async def fs_put(request):
  _fs_guard(request)
  path = _fs_path(request)
  d = os.path.dirname(path)
  os.makedirs(d, exist_ok=True)
  tmp = os.path.join(d, f".{os.path.basename(path)}.starview-part")
  n = 0
  try:
    with open(tmp, "wb") as f:  # noqa: ASYNC230  streamed upload: one chunk at a time, nothing to wait for
      async for chunk in request.content.iter_chunked(256 * 1024):
        f.write(chunk)
        n += len(chunk)
    os.replace(tmp, path)
  except Exception as e:
    try:
      os.unlink(tmp)
    except Exception:
      pass
    raise web.HTTPInternalServerError(text=f"write failed: {e}") from e
  mt = request.query.get("mtime")
  if mt:
    try:
      os.utime(path, (int(mt), int(mt)))
    except Exception:
      pass
  return web.json_response({"ok": True, "path": path, "size": n})


async def fs_op(request):
  _fs_guard(request)
  try:
    j = await request.json()
  except Exception:
    raise web.HTTPBadRequest(text="json body required") from None
  request["_json"] = j
  op = j.get("op")
  path = _fs_path(request)
  try:
    if op == "mkdir":
      os.makedirs(path, exist_ok=True)
    elif op == "rename":
      to = _fs_path(request, "to")
      os.rename(path, to)
    elif op == "delete":
      if path in ("/", "/data", "/data/openpilot", "/data/params"):
        raise web.HTTPForbidden(text=f"refusing to delete {path}")
      if await asyncio.to_thread(lambda: os.path.isdir(path) and not os.path.islink(path)):
        await asyncio.get_running_loop().run_in_executor(None, shutil.rmtree, path)
      else:
        os.unlink(path)
    else:
      raise web.HTTPBadRequest(text=f"unknown op {op}")
  except web.HTTPException:
    raise
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)}, status=400)
  return web.json_response({"ok": True})


async def http_nav_tile(request):
  """A map tile for the tablet's navigation map (nav_link.py -> owner.map_tile: cached on the comma, counted)."""
  require_paired(request)
  try:
    z, x, y = (int(request.match_info[k]) for k in ("z", "x", "y"))
  except ValueError:
    raise web.HTTPBadRequest(text="bad tile") from None
  try:
    tile = await asyncio.get_running_loop().run_in_executor(None, request.app["hub"].nav.tile, request.match_info["style"], z, x, y)
  except Exception as e:
    return web.json_response({"ok": False, "error": str(e)[:300]}, status=503)
  return web.Response(body=tile, content_type="image/png", headers={"Cache-Control": "private, max-age=900"})


async def http_status(request):
  require_paired(request)
  return web.json_response(request.app["hub"].status())


def storage_info():
  """Internal log storage + the USB archive stick, for the tablet's home screen (cheap: no du, no stick access)."""
  out = {"now": time.time()}  # noqa: TID251  compared with file mtimes (wall clock)
  try:
    st = os.statvfs("/data")
    out["internal"] = {"total_GB": round(st.f_blocks * st.f_frsize / 1e9, 1), "free_GB": round(st.f_bavail * st.f_frsize / 1e9, 1)}
    rd = "/data/media/0/realdata"
    segs = [e for e in os.scandir(rd) if e.is_dir()] if os.path.isdir(rd) else []
    out["internal"]["segments"] = len(segs)
    if segs:
      newest = max(segs, key=lambda e: e.stat().st_mtime)
      oldest = min(segs, key=lambda e: e.stat().st_mtime)
      out["internal"]["newest_time"] = newest.stat().st_mtime
      out["internal"]["oldest_time"] = oldest.stat().st_mtime
  except Exception as e:
    out["internal_error"] = str(e)
  from openpilot.starpilot.system.starview import logarchive
  stick = {"present": logarchive.stick_cached() is not None,   # AGNOS 20.5.2: no by-label link (patch 77)
           "auto": not os.path.exists("/data/starview/no_log_archive")}
  try:
    stick.update(json.load(open("/data/starview/log_archive_status.json")))
  except Exception:
    pass
  p = log_archive_progress()
  if p:
    stick["progress"] = p
  if LOG_ARCHIVE_LAST:
    stick["auto_last"] = dict(LOG_ARCHIVE_LAST)
  out["stick"] = stick
  return out


async def http_storage(request):
  require_paired(request)
  return web.json_response(await asyncio.get_running_loop().run_in_executor(None, storage_info))


async def http_regulatory(request):
  try:
    from openpilot.common.basedir import BASEDIR
    return web.FileResponse(os.path.join(BASEDIR, "selfdrive/assets/offroad/fcc.html"))
  except Exception as e:
    return web.Response(text=f"regulatory page unavailable: {e}", status=404)


async def http_index(request):
  require_paired(request)
  return web.Response(text=TEST_PAGE, content_type="text/html")


TEST_PAGE = (Path(__file__).resolve().parent / "test_page.html").read_text()


DISCOVERY_PORT = int(os.getenv("STARVIEW_DISCOVERY_PORT", "8091"))
DISCOVERY_MAGIC = b"STARVIEW?"


def discovery_thread(hub: Hub):
  """Answer UDP broadcasts 'STARVIEW?' on :8091 with a JSON identity, so the tablet finds us without a fixed IP.
  Test from any box on the link:  echo -n STARVIEW? | nc -u -b -w1 255.255.255.255 8091"""
  import socket
  s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
  try:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
  except OSError:
    pass
  s.bind(("0.0.0.0", DISCOVERY_PORT))
  while True:
    try:
      data, addr = s.recvfrom(256)
      if not data.startswith(DISCOVERY_MAGIC):
        continue
      h = hello(hub)
      reply = {"type": "starview", "port": PORT, "dongleId": h.get("dongleId", ""),
               "branch": h.get("branch", ""), "commit": h.get("commit", ""),
               "live_streaming": hub.live, "unix_ns": time.time_ns(),
               # USB tether peers are trusted until "usb needs key" is on; everyone else must scan the QR
               "pairing_required": pairing.usb_requires_key() or not pairing.is_usb_peer(addr[0])}
      # "STARVIEW? <nonce>": prove we hold the pairing key, so a paired tablet can ignore impostors
      cn = data[len(DISCOVERY_MAGIC):].strip().decode("ascii", "replace")
      if pairing.valid_nonce(cn):
        reply["proof"] = pairing.server_proof(reply["dongleId"], cn)
      reply = json.dumps(reply).encode()
      s.sendto(reply, addr)
    except Exception as e:
      cloudlog.warning(f"starview: discovery: {e}")
      time.sleep(0.5)


# ------------------------------------------------------------------------------------------ auto USB tethering
# The tablet falls back to charging-only after the cable is re-plugged (its "default USB configuration" isn't applied).
# With USB debugging on and this comma allowed once (HOME=/data/starview/adbhome adb devices -> "Allow"), switch it back
# ourselves: `svc usb setFunctions rndis` is what the tethering toggle does.  Touch /data/starview/no_auto_tether to disable.
ADB_HOME = "/data/starview/adbhome"
AUTO_TETHER_OFF = "/data/starview/no_auto_tether"


def _usb_link_up() -> bool:
  return bool(_usb_subnets())


def auto_tether_thread(hub=None):
  """Every 5 s: link up -> nothing; down -> every 20 s TetherWatch (tether.py): tethering on, or a USB reset when the
  tablet says rndis and no link comes. Idle while hub_power.py has the hub off (no tablet to reach)."""
  adb = shutil.which("adb")
  if adb is None or not os.path.isdir(ADB_HOME):
    cloudlog.info("starview: auto-tether off (no adb or no paired key in /data/starview/adbhome)")
    return
  env = dict(os.environ, HOME=ADB_HOME)

  def run(sn, *args):
    return subprocess.run([adb, "-s", sn, *args], capture_output=True, text=True, timeout=10, env=env).stdout

  watch = TetherWatch(run, log=cloudlog.warning)
  last_try = 0.0
  while True:
    time.sleep(5)
    try:
      if os.path.exists(AUTO_TETHER_OFF) or (hub is not None and not hub.hub_powered()):
        continue
      if _usb_link_up():
        watch.link_up()
        continue
      if time.monotonic() - last_try < 20:
        continue
      from openpilot.starpilot.system.starview import devperm
      devperm.grant_adb()   # the tablet's USB node (AGNOS 20.5.2, devperm.py)
      r = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=10, env=env)
      serials = [ln.split()[0] for ln in r.stdout.splitlines()[1:] if ln.strip().endswith("device")]
      if not serials:
        continue
      last_try = time.monotonic()
      # AGNOS 20.5.2: NetworkManager leaves the tablet's tethering link unaddressed - the comma joins it itself
      if devperm.tether_links(("rndis_host", "cdc_ncm")):
        cidrs = [c for sn in serials for c in devperm.tablet_addrs(run(sn, "shell", "ip", "-4", "-o", "addr", "show"))]
        if devperm.address_tether_links(cidrs):
          continue
      watch.step(last_try, serials)
    except Exception as e:
      cloudlog.warning(f"starview: auto-tether: {e}")


def hub_power_thread(hub):
  """hub_power.py: the comma's USB-C port off a while after the car turns off, on again when it starts (or the CAN
  bus wakes). pandaStates (conflated) every 0.5 s with the car off, 1 s with it on; CAN only read with the car off."""
  from openpilot.common.hardware.usb import usb_host_connected
  from openpilot.starpilot.system.starview import hub_drop
  hp = HubPower(device_mode=usb_host_connected, log=cloudlog.warning, cutoff_tenths=hub.comma_cutoff_tenths,
                busy=lambda: log_archive_progress() is not None, drop_state=hub_drop.STATE)
  hub.hubpower = hp
  try:
    hp.ensure_on("StarView started")
  except Exception as e:
    cloudlog.warning(f"starview: hub power: {e}")
  ps_sock = messaging.sub_sock("pandaStates", conflate=True)
  can_sock = None
  ignition = None
  volts = amps = None
  last_rx = 0.0
  while True:
    time.sleep(1.0 if hp.car else 0.5)
    try:
      now = time.monotonic()
      b = messaging.recv_one_or_none(ps_sock)
      if b is not None:
        last_rx = now
        ps = b.pandaStates
        ignition = any(p.ignitionLine or p.ignitionCan for p in ps) if len(ps) else False
        known = [p for p in ps if str(p.pandaType) != "unknown"]
        volts = known[0].voltage if len(known) == 1 else None
        amps = known[0].current if len(known) == 1 else None   # the comma's own input current (comma four; 0 on others)
      ign = ignition if now - last_rx <= HUB_STALE_S else None
      can_active = False
      if ign is False and not hub.started:
        if can_sock is None:
          can_sock = messaging.sub_sock("can", conflate=True)
        can_active = messaging.recv_one_or_none(can_sock) is not None
      elif can_sock is not None:
        can_sock = None
      hp.tick(now, ign, bool(hub.started), can_active, volts, amps)
    except Exception as e:
      cloudlog.warning(f"starview: hub power: {e}")


# ------------------------------------------------------------------------------------------ tablet screen follows the car
# Car off (ignition off, from the panda - NOT "force offroad") for TABLET_SLEEP_S -> tablet screen off; car on -> screen
# on and StarView in front. Uses the same adb pairing as auto-tethering. Acts on ignition changes only, so it never
# fights you if you wake the tablet by hand while parked.  Off: touch /data/starview/no_tablet_power.
# Delay: echo 60 > /data/starview/tablet_sleep_delay  (seconds, default 30).
TABLET_POWER_OFF = "/data/starview/no_tablet_power"
TABLET_SLEEP_DELAY = "/data/starview/tablet_sleep_delay"


def _adb(*args, timeout=10):
  adb = shutil.which("adb")
  if adb is None:
    return None
  env = dict(os.environ, HOME=ADB_HOME)
  from openpilot.starpilot.system.starview import devperm
  devperm.grant_adb()   # the tablet's USB node (AGNOS 20.5.2, devperm.py)
  r = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=timeout, env=env)
  serials = [ln.split()[0] for ln in r.stdout.splitlines()[1:] if ln.strip().endswith("device")]
  if not serials:
    return None
  return subprocess.run([adb, "-s", serials[0], *args], capture_output=True, text=True, timeout=timeout, env=env)


def _tablet_awake():
  r = _adb("shell", "dumpsys", "power")
  if r is None:
    return None
  for ln in r.stdout.splitlines():
    if "mWakefulness=" in ln:
      return "Awake" in ln
  return None


STARVIEW_PKG = "com.starpilot.starview"


def _tablet_front():
  """The app in front on the tablet (its focused activity's package), or None when that can't be told."""
  r = _adb("shell", "dumpsys", "window")
  if r is None:
    return None
  for key in ("mFocusedApp=", "mCurrentFocus="):
    for ln in r.stdout.splitlines():
      if key in ln:
        m = re.search(r"\b([A-Za-z][\w.]*\.[\w.]+)/", ln)
        if m:
          return m.group(1)
  return None


_HOME_PKG = []


def _tablet_home():
  """The tablet's home screen (launcher) package, asked once."""
  if not _HOME_PKG:
    r = _adb("shell", "cmd", "package", "resolve-activity", "--brief", "-a", "android.intent.action.MAIN",
             "-c", "android.intent.category.HOME")
    if r is None:
      return None
    lines = [ln.strip() for ln in r.stdout.splitlines() if "/" in ln]
    _HOME_PKG.append(lines[-1].split("/")[0] if lines else "")
  return _HOME_PKG[0] or None


def _may_cover(front) -> bool:
  """Whether StarView may be put in front of [front] (the package in front on the tablet): nothing told, StarView
  itself, the home screen, the lock screen / system UI. Never another app the driver is using."""
  if front is None or front == STARVIEW_PKG or front == "com.android.systemui" or "launcher" in front.lower():
    return True
  return front == _tablet_home()


def _tablet_wake(awake: bool) -> str:
  """Car on: screen on, and StarView in front - but only started when it isn't already in front. Starting its main
  screen (singleTask) while StarView shows Settings or any other of its screens would close them all and drop the
  driver back on the main screen. Returns what it did."""
  if not awake:
    _adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
  if _tablet_front() == STARVIEW_PKG:
    return "woke" if not awake else "nothing"
  _adb("shell", "am", "start", "-n", f"{STARVIEW_PKG}/.MainActivity")
  return "started"


def tablet_power_thread():
  if shutil.which("adb") is None or not os.path.isdir(ADB_HOME):
    cloudlog.info("starview: tablet power follow off (no adb or no paired key)")
    return
  sock = messaging.sub_sock("pandaStates", conflate=True)
  ignition = None
  last_rx = 0.0
  off_since = None
  want = None          # "wake" / "sleep": a pending action, retried until the tablet confirms it
  while True:
    time.sleep(1)
    try:
      b = messaging.recv_one_or_none(sock)
      now = time.monotonic()
      if b is not None:
        last_rx = now
        ps = b.pandaStates
        ign = any(p.ignitionLine or p.ignitionCan for p in ps) if len(ps) else False
        if ign != ignition:
          if ignition is not None or ign:   # first reading: only act if the car is on (the comma just booted with it)
            cloudlog.info(f"starview: ignition {'ON' if ign else 'OFF'}")
            want = "wake" if ign else None
          off_since = None if (ign or ignition is None) else now   # a real ON->OFF change, not the first reading
          ignition = ign
      if now - last_rx > 10 or os.path.exists(TABLET_POWER_OFF):
        continue
      if ignition is False and off_since is not None:
        try:
          delay = float(open(TABLET_SLEEP_DELAY).read().strip())
        except Exception:
          delay = 30.0
        if now - off_since >= delay:
          want = "sleep"
          off_since = None
      if want is None:
        continue
      awake = _tablet_awake()
      if awake is None:
        continue                          # tablet not reachable yet (booting / tethering coming up): try again
      if want == "wake":
        cloudlog.warning(f"starview: car on -> tablet: {_tablet_wake(awake)}")
      elif want == "sleep" and awake:
        _adb("shell", "input", "keyevent", "KEYCODE_SLEEP")
        cloudlog.warning("starview: car off -> tablet screen off")
      want = None
    except Exception as e:
      cloudlog.warning(f"starview: tablet power: {e}")


def tablet_flag_thread(hub):
  """Own 1 s heartbeat for the tablet-mode flag, so a busy reader thread (video fan-out on a loaded comma) can't let
  the flag go stale and wake the comma screen (the UI treats a flag older than 5 s as 'tablet gone')."""
  while True:
    try:
      hub._flag_t = 0.0
      hub.tablet_flag_tick(time.monotonic())
    except Exception as e:
      cloudlog.warning(f"starview: tablet flag: {e}")
    try:
      hub.openpilot_tick()
    except Exception as e:
      cloudlog.warning(f"starview: openpilot check: {e}")
    try:
      hub.video_health_tick()
    except Exception as e:
      cloudlog.warning(f"starview: video health: {e}")
    try:
      hub.drive_hold_tick()
    except Exception as e:
      cloudlog.warning(f"starview: drive hold: {e}")
    try:
      hub.offline_tick(time.monotonic())
    except Exception as e:
      cloudlog.warning(f"starview: offline: {e}")
    time.sleep(1.0)


# the tablet's Lock / Unlock, answered by card (selfdrive/car/card.py reads the request twice a second)
DOOR_REQUEST = "/dev/shm/starview_door_request"
DOOR_RESULT = "/dev/shm/starview_door_result"
LOCKS = "/dev/shm/starview_locks"   # the doors' real lock state, from card (door_locks.py)
LOG_ARCHIVE_PROGRESS = "/dev/shm/starview_logarchive_progress.json"
LOG_ARCHIVE_LAST: dict = {}   # the auto copy's last start: when, exit code, last line of output (for the storage page)


def log_archive_progress():
  """The running copy's progress (logarchive.py writes it to RAM every 2 s), or None. A file left by a killed copy
  is ignored: its pid is gone."""
  try:
    with open(LOG_ARCHIVE_PROGRESS) as f:
      p = json.load(f)
    os.kill(int(p["pid"]), 0)
    return p
  except Exception:
    return None


class ArchiveDue:
  """When the log copy runs (patch 73). Before: every 5 min while offroad, so after parking it often started just
  as the hub (and the stick on it) switched off 5 min later. Now: START_S after openpilot goes offroad - the car off
  or forced offroad, the same thing here - then again every AGAIN_S while it stays offroad. Polled every POLL_S
  (one param read)."""
  POLL_S = 5.0
  START_S = 15.0       # loggerd closes the drive's last segment
  AGAIN_S = 300.0

  def __init__(self):
    self.off_at = None   # monotonic time openpilot went offroad (None while onroad or after the first run)
    self.last = None     # monotonic time the last run ended
    self.was_on = True   # starviewd starting counts as just gone offroad

  def tick(self, now: float, onroad: bool) -> bool:
    if onroad:
      self.was_on, self.off_at = True, None
      return False
    if self.was_on:
      self.was_on, self.off_at = False, now
    if self.off_at is not None:
      return now - self.off_at >= self.START_S
    return self.last is None or now - self.last >= self.AGAIN_S

  def ran(self, now: float):
    self.off_at = None
    self.last = now


def log_archive_thread():
  """Parked only: copy finished drives from internal storage to the USB stick (logarchive.py mounts, copies, unmounts).
  loggerd itself always records to internal storage - a stalling stick can never reach the driving processes."""
  # bundled with this file; the old installer copied it to /data/starview instead
  bundled = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logarchive.py")
  script = bundled if os.path.exists(bundled) else "/data/starview/logarchive.py"
  params = Params()
  due = ArchiveDue()
  time.sleep(90)
  while True:
    try:
      if due.tick(time.monotonic(), compat.is_onroad(params)) and os.path.exists(script) and \
         not os.path.exists("/data/starview/no_log_archive"):
        t = time.time()  # noqa: TID251  shown as a time on the tablet
        LOG_ARCHIVE_LAST.clear()
        LOG_ARCHIVE_LAST.update(time=t, running=True)
        r = subprocess.run(["nice", "-n", "19", "ionice", "-c3", "python3", script, "--once"],
                           capture_output=True, text=True, timeout=4 * 3600)
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        LOG_ARCHIVE_LAST.update(running=False, rc=r.returncode, out=(tail[-1] if tail else "")[:300])
        due.ran(time.monotonic())
    except Exception as e:
      if LOG_ARCHIVE_LAST.get("running"):
        LOG_ARCHIVE_LAST.update(running=False, rc=None, out=f"stopped: {e}"[:300])
      cloudlog.warning(f"starview: log archive: {e}")
      due.ran(time.monotonic())
    time.sleep(ArchiveDue.POLL_S)


def doorbelt_thread():
  """Car off: read the finished drives' logs for every door and seat-belt switch (doorbelt.py scan) at the lowest CPU
  and I/O priority, like the log copy. A directory listing every RUN_EVERY_S when there's nothing new; nothing while
  the car is on - the scan itself stops too when it turns on."""
  params = Params()
  time.sleep(120)
  while True:
    try:
      if not compat.is_onroad(params) and doorbelt.scan_progress() is None and doorbelt.pending():
        r = subprocess.run(["nice", "-n", "19", "ionice", "-c3", sys.executable, "-m", "openpilot.starpilot.system.starview.doorbelt", "scan"],
                           capture_output=True, text=True, timeout=2 * 3600)
        if r.returncode != 0:
          cloudlog.warning(f"starview: doors & belts scan: {(r.stderr or '').strip()[-300:]}")
    except Exception as e:
      cloudlog.warning(f"starview: doors & belts: {e}")
    time.sleep(doorbelt.RUN_EVERY_S)


# ------------------------------------------------------------------------------------------ TechStream
# Toyota diagnostics on the tablet (techstream/, from toyopilot): the page is served from techstream/web (built from
# techstream/web_src), its API under /api/toyota like toyopilot's LANLink so the page works unchanged. The page and its
# files only need a local peer (no secrets in them); every /api/toyota call needs the tablet's session like the rest.
TECHSTREAM_WEB = Path(__file__).resolve().parent / "techstream" / "web"
CARSTATE_FRESH_S = 2.0


def techstream_parked(hub) -> bool:
  """carState newer than 2 s (only there while the tablet is connected), in Park, standing still."""
  t_raw = hub.last_raw.get("carState")
  if t_raw is None or time.monotonic() - t_raw[0] > CARSTATE_FRESH_S:
    return False
  try:
    from openpilot.cereal import log
    with log.Event.from_bytes(t_raw[1]) as ev:
      cs = ev.carState
      return str(cs.gearShifter) == "park" and bool(cs.standstill) and cs.vEgo < 0.1
  except Exception:
    return False


def techstream_api(app):
  ts = app.get("techstream")
  if ts is None:
    from openpilot.starpilot.system.starview.techstream import api as ts_api
    hub = app["hub"]
    ts = ts_api.create(is_offroad=lambda: Params().get_bool("IsOffroad"), is_parked=lambda: techstream_parked(hub))
    stop = threading.Event()
    threading.Thread(target=ts.watchdog, args=(stop,), name="techstream-watchdog", daemon=True).start()
    import atexit
    atexit.register(lambda: (stop.set(), ts.session.exit()))
    app["techstream"] = ts
  return ts


async def techstream_page(request):
  _require_local(request)
  name = request.match_info.get("name") or "index.html"
  f = (TECHSTREAM_WEB / name).resolve()
  if TECHSTREAM_WEB not in f.parents or not f.is_file():
    raise web.HTTPNotFound()
  headers = {"Cache-Control": "no-cache"} if f.name == "index.html" else {"Cache-Control": "public, max-age=31536000, immutable"}
  return web.FileResponse(f, headers=headers)


async def techstream_call(request):
  require_paired(request)
  ts = techstream_api(request.app)
  method = request.match_info.route.name
  args = []
  if "key" in request.match_info:
    args.append(request.match_info["key"])
  if "backup_id" in request.match_info:
    args.append(request.match_info["backup_id"])
  if request.method == "POST" and method in ("customizations_scan", "customization_write", "dtc_scan", "dtc_clear", "live_read",
                                             "tests_check", "test_start", "test_stop", "test_ping"):
    try:
      body = await request.json()
    except Exception:
      body = {}
    args.append(body if isinstance(body, dict) else {})
  code, body = await asyncio.get_running_loop().run_in_executor(None, lambda: getattr(ts, method)(*args))
  if body is None:
    return web.Response(status=204)
  return web.json_response(body, status=code)


TECHSTREAM_ROUTES = [
  ("GET", "/api/toyota/session", "session_get"),
  ("GET", "/api/toyota/catalog", "catalog_get"),
  ("POST", "/api/toyota/session/enter", "session_enter"),
  ("POST", "/api/toyota/session/exit", "session_exit"),
  ("POST", "/api/toyota/customizations/scan", "customizations_scan"),
  ("POST", "/api/toyota/customizations/{key}/write", "customization_write"),
  ("POST", "/api/toyota/customizations/{key}/probe", "customization_probe"),
  ("GET", "/api/toyota/backups", "backups_list"),
  ("POST", "/api/toyota/backups/{backup_id}/restore", "backup_restore"),
  ("POST", "/api/toyota/dtc/scan", "dtc_scan"),
  ("POST", "/api/toyota/dtc/clear", "dtc_clear"),
  ("POST", "/api/toyota/live/read", "live_read"),
  ("GET", "/api/toyota/tests", "tests_list"),
  ("POST", "/api/toyota/tests/check", "tests_check"),
  ("POST", "/api/toyota/tests/start", "test_start"),
  ("POST", "/api/toyota/tests/stop", "test_stop"),
  ("POST", "/api/toyota/tests/ping", "test_ping"),
]


BLE_DOOR_OFF = "/data/starview/no_ble_door"


def start_ble_door(hub):
  """StarLock on the phone over Bluetooth (ble_door.py): advertised while openpilot is started and for 30 min after
  (hub.ble_wanted). Off with /data/starview/no_ble_door. Without dbus / bluez it just doesn't start - Wi-Fi keeps
  working."""
  if os.path.exists(BLE_DOOR_OFF):
    return
  try:
    from openpilot.starpilot.system.starview import ble_door
    ble_door.start(hub.ops.dongle_id, lambda cmd, sound, beeps=None: hub._door({"cmd": cmd, "sound": sound, "beeps": beeps}),
                   hub.ble_wanted, autolock=hub.autolock_settings, signal=hub.phone_signal.latest, locks=hub.lock_state,
                   window=hub.window_close)
    hub.autolock.announce = ble_door.announce   # what auto-lock did goes to StarLock
    threading.Thread(target=locks_watch, args=(hub, ble_door), name="starview-locks", daemon=True).start()
  except Exception as e:
    cloudlog.warning(f"starview: ble door: {e}")


def locks_watch(hub, ble_door, period=1.0, rounds=None):
  """The doors' lock state to StarLock as soon as it changes (fob, door button, StarLock itself) or the car turns on /
  off: one stat() a second."""
  last = None
  while rounds is None or rounds > 0:
    try:
      msg = ble_door.locks_message(hub.lock_state())
      if msg != last:
        last = msg
        ble_door.announce(msg)
    except Exception as e:
      cloudlog.warning(f"starview: locks: {e}")
    if rounds is not None:
      rounds -= 1
    time.sleep(period)


FOB_OFF = "/data/starview/no_fob"


def start_fob(hub):
  """The key fob through an RTL-SDR dongle (fob.py): car on in Park - a press locks / unlocks; car just turned off -
  holding Lock closes the windows. The radio only runs then (and with the dongle plugged in). Off for good with
  /data/starview/no_fob; the tablet's switch turns it off too."""
  if os.path.exists(FOB_OFF):
    return
  try:
    from openpilot.starpilot.system.starview import autolock, fob

    def door(cmd):
      cfg = autolock.load_config()    # StarLock's horn / beep settings
      return hub._door({"cmd": cmd, "sound": cfg["sound"], "beeps": cfg["lock_beeps" if cmd == "lock" else "unlock_beeps"]})

    hub.fob = fob.FobWatch(started=lambda: hub.started, after_off=lambda: not hub.started and not hub.openpilot_down and hub.ble_wanted() and hub.hub_powered(),
                           door=door,
                           lock_state=hub.lock_state, window=hub.window_close, log=cloudlog.warning)
    threading.Thread(target=fob.run, args=(hub.fob,), name="starview-fob", daemon=True).start()
  except Exception as e:
    cloudlog.warning(f"starview: key fob: {e}")


def _wip_key(wip):
  """What in the wipers widget's status is pushed at once (what it's doing), not with the once-a-second push."""
  return None if not wip else (wip.get("m"), wip.get("st"), wip.get("lv"), wip.get("iv"))


def auto_wipers_thread(hub, period: float = 2.0, rounds=None):
  """Automatic wipers (auto_wipers.py, fork patches 98 - 100): the watcher runs as its own process while openpilot is
  started (not a drive replay) and its mode isn't "off"; stopped as the car turns off. It reads the road camera, logs
  to /data/starview/wipers/ and in Auto asks card for wipes through its own request file."""
  from openpilot.starpilot.system.starview import auto_wipers
  sup = auto_wipers.Supervisor(log=cloudlog.warning)
  try:
    while rounds is None or rounds > 0:
      try:
        sup.tick(bool(hub.started) and not hub._replaying() and auto_wipers.mode() != "off", time.monotonic())
      except Exception as e:
        cloudlog.warning(f"starview: auto wipers: {e}")
      if rounds is not None:
        rounds -= 1
      time.sleep(period)
  finally:
    sup.stop()


def start_autolock(hub):
  """StarLock auto-lock / auto-unlock (autolock.py): idle (two stat() calls every 0.5 s) unless switched on in StarLock
  and armed by the driver's door closing in Park."""
  from openpilot.starpilot.system.starview import autolock
  threading.Thread(target=autolock.run, args=(hub.autolock, lambda: hub.started), name="starview-autolock", daemon=True).start()


def main():
  import atexit
  atexit.register(lambda: os.path.exists(Hub.TABLET_FLAG) and os.unlink(Hub.TABLET_FLAG))
  loop = asyncio.new_event_loop()
  asyncio.set_event_loop(loop)
  app = web.Application(client_max_size=1024 * 1024)
  app["hub"] = Hub(loop)
  threading.Thread(target=discovery_thread, args=(app["hub"],), name="starview-discovery", daemon=True).start()
  threading.Thread(target=auto_tether_thread, args=(app["hub"],), name="starview-tether", daemon=True).start()
  threading.Thread(target=hub_power_thread, args=(app["hub"],), name="starview-hubpower", daemon=True).start()
  threading.Thread(target=tablet_power_thread, name="starview-tabletpower", daemon=True).start()
  threading.Thread(target=log_archive_thread, name="starview-logarchive", daemon=True).start()
  threading.Thread(target=doorbelt_thread, name="starview-doorbelt-scan", daemon=True).start()
  threading.Thread(target=tablet_flag_thread, args=(app["hub"],), name="starview-tabletflag", daemon=True).start()
  start_ble_door(app["hub"])
  start_autolock(app["hub"])
  start_fob(app["hub"])
  threading.Thread(target=auto_wipers_thread, args=(app["hub"],), name="starview-autowipers", daemon=True).start()
  app.add_routes([
    web.get("/", http_index),
    web.get("/status", http_status),
    web.get("/storage", http_storage),
    web.get("/regulatory", http_regulatory),
    web.get("/term", ws_term),
    web.get("/hello", http_hello),
    web.post("/auth", http_auth),
    web.get("/nav/tile/{style}/{z:[0-9]+}/{x:[0-9]+}/{y:[0-9]+}.png", http_nav_tile),
    web.get("/fs/list", fs_list),
    web.get("/fs/walk", fs_walk),
    web.get("/fs/get", fs_get),
    web.put("/fs/put", fs_put),
    web.post("/fs/op", fs_op),
    web.get("/data", ws_data),
    web.get("/video/{cam}", ws_video),
    web.get("/techstream/", techstream_page),
    web.get("/techstream/{name:.+}", techstream_page),
  ])
  for method, path, name in TECHSTREAM_ROUTES:
    app.router.add_route(method, path, techstream_call, name=name)
  cloudlog.info(f"starview: listening on {HOST}:{PORT}")
  print(f"starviewd listening on http://{HOST}:{PORT}/", flush=True)
  # shutdown_timeout: on a stop, don't wait the default 60 s for the tablet's websocket - the watcher restarting it
  # (code changed) would time out meanwhile and fall back to running starviewd inside the manager
  web.run_app(app, host=HOST, port=PORT, loop=loop, print=None, access_log=None, shutdown_timeout=2)


if __name__ == "__main__":
  main()
