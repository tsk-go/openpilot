"""The last 50 minutes of driving as one file for a computer: every CAN message, openpilot's states and alerts, no VIN, no video,
no position. Saves /data/forddrive/ford-check.zip; read_can.py reads the .can files in it.
"""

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
S = [p for p in S if os.path.getmtime(p) > os.path.getmtime(S[-1]) - 3000][-30:]
D = "/data/forddrive"
os.makedirs(D, exist_ok=True)
Z = zipfile.ZipFile(D + "/ford-check.zip", "w", zipfile.ZIP_DEFLATED)
K = {
  "carParams": 1,
  "pandaStates": 1,
  "peripheralState": 10,
  "onroadEvents": 1,
  "selfdriveState": 10,
  "carControl": 10,
  "controlsState": 20,
  "aolAxisState": 10,
  "starpilotCarState": 20,
  "errorLogMessage": 1,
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
          if s not in (2,) and a < 1792 and a not in (1034, 1122, 1123, 1124):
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
print("SAVED", D + "/ford-check.zip", os.path.getsize(D + "/ford-check.zip") // 1000, "KB")
