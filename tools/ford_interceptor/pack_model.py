"""As pack_steer.py, the last 5 minutes recorded (or as many as given: pack_model.py 30), with what the driving model saw, the calibration, the learned values and the settings, and
every 0x3D3 with what the wheel did. Saves /data/forddrive/ford-steer.zip. No video, no places, no VIN."""

import sys

sys.path.insert(0, "/data/openpilot")
import os
import glob
import json
import struct
import zipfile
import collections
import subprocess
import zstandard as z
from openpilot.cereal import log
from openpilot.common.params import Params

os.nice(5)
H = {"version": subprocess.run(["git", "-C", "/data/openpilot", "log", "-1", "--format=%h %s"], capture_output=True, text=True).stdout.strip()}
for k in ("FordPrefLateralControl", "FordPrefSteerAngleCurvature", "AlphaLongitudinalEnabled", "ExperimentalMode", "IgnoreIgnitionLine", "custom_profile_curv"):
  try:
    H[k] = str(Params().get(k))
  except Exception as x:
    H[k] = repr(x)
try:
  from openpilot.starpilot.models import manager

  H["model"] = repr(manager.preferences(manager.ROOT))
except Exception as x:
  H["model"] = repr(x)
S = sorted(glob.glob("/data/media/0/realdata/*--*/rlog.zst"), key=os.path.getmtime)
MIN = int(sys.argv[1]) if len(sys.argv) > 1 else 5
S = [p for p in S if os.path.getmtime(p) > os.path.getmtime(S[-1]) - 60 * MIN]
os.makedirs("/data/forddrive", exist_ok=True)
F = "/data/forddrive/ford-steer.zip"
Z = zipfile.ZipFile(F, "w", zipfile.ZIP_DEFLATED)


PIECE = 4 << 20


def events(path):
  """The recording's messages, never more than a few MB of it unpacked."""
  with open(path, "rb") as f:
    source = z.ZstdDecompressor().stream_reader(f, read_across_frames=True) if path.endswith(".zst") else f
    left = b""
    while True:
      new = source.read(PIECE)
      left += new
      at = 0
      while at + 8 <= len(left):
        n = int.from_bytes(left[at : at + 4], "little") + 1
        head = (4 + 4 * n + 7) // 8 * 8
        if n > 512:
          raise ValueError("not a recording")
        if at + head > len(left):
          break
        size = head + 8 * sum(int.from_bytes(left[at + 4 + 4 * i : at + 8 + 4 * i], "little") for i in range(n))
        if at + size > len(left):
          break
        at += size
      if at:
        yield from log.Event.read_multiple_bytes(left[:at])
      left = left[at:]
      if not new:
        return


def rnd(q):
  return [round(x, 3) for x in q]


for p in S:
  n = p.split("/")[-2]
  b = bytearray()
  J = []
  q = collections.Counter()
  try:
    for e in events(p):
      try:
        w = e.which()
      except Exception:
        continue
      q[w] += 1
      c = q[w]
      t = e.logMonoTime
      o = None
      if w in ("can", "sendcan"):
        for f in getattr(e, w):
          s = f.src + (64 if w == "sendcan" else 0)
          if s in (0, 64, 128, 192) and f.address in (979, 970, 972, 1045, 145, 126, 130, 131, 374, 531, 357, 515, 535):
            b += struct.pack("<QHBB", t // 1000, f.address, s, len(f.dat)) + f.dat
      elif w == "carControl" and c % 5 == 0:
        m = e.carControl
        o = [m.latActive, m.actuators.curvature, m.longActive, round(m.actuators.accel, 2)]
      elif w == "carState" and c % 5 == 0:
        m = e.carState
        o = [
          round(m.vEgo, 2),
          round(m.steeringAngleDeg, 1),
          round(m.steeringTorque, 2),
          m.steeringPressed,
          m.leftBlinker,
          m.rightBlinker,
          m.gasPressed,
          m.brakePressed,
          m.cruiseState.enabled,
          str(m.gearShifter),
        ]
      elif w == "modelV2" and c % 5 == 0:
        m = e.modelV2
        o = {
          "x": rnd(m.position.x)[:26:2],
          "y": rnd(m.position.y)[:26:2],
          "lane": [rnd([l.y[0], l.y[8], l.y[14]]) for l in m.laneLines],
          "p": rnd(m.laneLineProbs),
          "edge": [rnd([l.y[0], l.y[8], l.y[14]]) for l in m.roadEdges],
          "k": m.action.desiredCurvature,
          "yaw": rnd(m.orientationRate.z)[:12],
        }
      elif w in ("extrinsicsCalibration", "vehicleParameters", "lateralDelay") and (c == 1 or c % 40 == 0):
        o = getattr(e, w).to_dict()
        for k in ("points", "debugFilterState", "extrinsicMatrix", "deprecated"):
          o.pop(k, 0)
      elif w == "carParams" and c == 1:
        o = e.carParams.to_dict()
        o.pop("carVin", 0)
        o.pop("carFw", 0)
      elif w == "selfdriveState" and c % 10 == 0:
        o = [e.selfdriveState.enabled, e.selfdriveState.alertText1, e.selfdriveState.alertText2]
      elif w == "initData":
        o = {"commit": e.initData.gitCommit[:9]}
      if o is not None:
        J.append([t // 1000000, w, o])
  except Exception as x:
    J.append(repr(x))
  J.append(dict(q))
  Z.writestr(n + ".can", bytes(b))
  Z.writestr(n + ".json", json.dumps(J, default=repr))
  print(n, len(b) // 1000, "KB", flush=True)
Z.writestr("info.json", json.dumps(H, default=repr))
Z.close()
print("SAVED", F, os.path.getsize(F) // 1000, "KB")
