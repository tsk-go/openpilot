"""The car openpilot takes it for, panda faults, and what the power steering says about lane centering. Car on, ~10 s, listens only."""

import sys

sys.path.insert(0, "/data/openpilot")
import time
import collections as C
import openpilot.cereal.messaging as m
from opendbc.car.structs import car
from openpilot.common.params import Params

c = m.log_from_bytes(Params().get("CarParams"), car.CarParams)
print(
  "1 car:", c.carFingerprint, "/", str(c.transmissionType), "/ minimum mph", max(0, round(c.minEnableSpeed * 2.237)), "/ dashcam only", c.dashcamOnly
)
s = m.sub_sock("can", timeout=300)
x = m.SubMaster(["pandaStates", "carState", "onroadEvents"])
n = C.Counter()
p = C.Counter()
e = time.monotonic() + 8
while time.monotonic() < e:
  g = m.recv_one(s)
  x.update(0)
  for f in g.can if g else []:
    n[(f.src, f.address)] += 1
    if (f.src, f.address) == (0, 972):
      p[(f.dat[2] & 7, f.dat[4] >> 6, (f.dat[0] >> 4) & 3, (f.dat[0] >> 6) & 1)] += 1
for q in x["pandaStates"]:
  print(
    "2 panda:",
    "GOOD, no fault" if len(q.faults) == 0 else "FAULT " + str(list(q.faults)),
    "/ mode",
    str(q.safetyModel),
    "/ noise",
    q.canState1.irq0CallRate,
  )
print("3 car state: valid", x["carState"].canValid, "/ gear", str(x["carState"].gearShifter))
print("4 heard from car: main", n[(0, 972)], "camera side", n[(2, 972)], "/ lane messages sent", n[(128, 979)])
S = ["Unavailable", "Available", "Steering", "RampOut", "Denied", "5", "6", "7"]
print(
  "5 steering computer:", [(S[a], "capability " + str(b), "avail " + str(d), "denied" if z else "not denied", k) for (a, b, d, z), k in p.items()]
)
print("6 alerts:", [str(v.name) for v in x["onroadEvents"]])
