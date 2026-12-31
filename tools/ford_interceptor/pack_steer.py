"""As pack_drive.py, the last 90 minutes, only what steering needs. Saves /data/forddrive/ford-steer.zip."""

import sys

sys.path.insert(0, "/data/openpilot")
import os
import glob
import json
import struct
import zipfile
import collections
import zstandard as z
from openpilot.cereal import log

os.nice(15)
S = sorted(glob.glob("/data/media/0/realdata/*--*/rlog.zst"), key=os.path.getmtime)
S = [p for p in S if os.path.getmtime(p) > os.path.getmtime(S[-1]) - 5400][-60:]
D = "/data/forddrive"
os.makedirs(D, exist_ok=True)
Z = zipfile.ZipFile(D + "/ford-steer.zip", "w", zipfile.ZIP_DEFLATED)
K = {
  "carParams": 1,
  "pandaStates": 20,
  "onroadEvents": 1,
  "selfdriveState": 20,
  "carControl": 5,
  "carState": 10,
  "controlsState": 10,
  "vehicleParameters": 20,
  "drivingModelData": 4,
}
for p in S:
  n = p.split("/")[-2]
  b = bytearray()
  J = []
  q = collections.Counter()
  try:
    d = z.ZstdDecompressor().stream_reader(open(p, "rb"), read_across_frames=True).read()
    for e in log.Event.read_multiple_bytes(d):
      w = e.which()
      q[w] += 1
      if w in ("can", "sendcan"):
        t = e.logMonoTime // 1000
        for c in getattr(e, w):
          a = c.address
          s = c.src + (64 if w == "sendcan" else 0)
          if s in (0, 64, 128, 192) and a in (979, 970, 972, 1045, 514, 145, 126, 130, 357, 131, 374, 531):
            b += struct.pack("<QHBB", t, a, s, len(c.dat)) + c.dat
      elif w in K and q[w] % K[w] == 0:
        o = e.to_dict()
        o.get("carParams", {}).pop("carVin", 0)
        J.append(o)
  except Exception as x:
    J.append(repr(x))
  J.append(dict(q))
  Z.writestr(n + ".can", bytes(b))
  Z.writestr(n + ".json", json.dumps(J, default=repr))
  print(n, len(b) // 1000, "KB")
Z.close()
print("SAVED", D + "/ford-steer.zip", os.path.getsize(D + "/ford-steer.zip") // 1000, "KB")
