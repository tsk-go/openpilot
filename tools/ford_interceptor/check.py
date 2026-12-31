"""Status of cruise, brakes, engine computer and dashboard, then the trouble codes of the brakes and the power steering.
Car on, in Park, ~10 s. Listens only; for the codes openpilot lets go of the car for a few seconds. Never clears a code.
"""
# ruff: noqa: UP031

import sys

sys.path.insert(0, "/data/openpilot")
import time
import collections as C
import openpilot.cereal.messaging as m
from openpilot.common.params import Params
from opendbc.car.structs import car

p = Params()
r = p.get("CarParams")
c = m.log_from_bytes(r, car.CarParams) if r else None
print("A switch is", "ON" if p.get_bool("AlphaLongitudinalEnabled") else "OFF")
print("B openpilot gas and brake this start =", "no car yet" if c is None else "ON" if c.openpilotLongitudinalControl else "OFF")
s = m.sub_sock("can", timeout=300)
q = m.sub_sock("pandaStates", timeout=100)
u = m.sub_sock("selfdriveState", timeout=100)
B = C.defaultdict(C.Counter)
N = C.Counter()
W = "?"
v = None
T = C.Counter()
e = time.monotonic() + 8
while time.monotonic() < e:
  g = m.recv_one(s)
  x = m.recv_one_or_none(q)
  if x and len(x.pandaStates):
    W = "ON, by the key" if x.pandaStates[0].ignitionCan else "ON, by the wire" if x.pandaStates[0].ignitionLine else "OFF"
  x = m.recv_one_or_none(u)
  if x:
    T[x.selfdriveState.alertText1 + " / " + x.selfdriveState.alertText2] += 1
  for f in g.can if g else []:
    d = f.dat
    a = f.address
    if a == 390:
      N[f.src] += 1
    if f.src:
      continue
    if a == 1045:
      v = ((d[0] << 8) | d[1]) * 0.01
    if a == 531:
      B["1 brakes: adaptive cruise braking"]["DISABLED" if d[5] >> 4 & 1 else "READY"] += 1
      B["2 brakes: parking brake side"]["DISABLED" if d[4] & 1 else "READY"] += 1
      B["3 brakes: refusing right now"]["YES" if d[5] >> 2 & 1 else "no"] += 1
      B["4 brakes: telling cruise to stay off"]["YES" if d[5] >> 7 else "no"] += 1
    if a == 357:
      B["5 engine: cruise is"][["off", "REFUSED", "standby, REFUSED", "ready", "active", "active", "6", "7"][d[1] & 7]] += 1
      B["6 engine: adaptive cruise"][["normal", "waiting", "NOT ALLOWED", "3", "4", "5", "6", "7"][d[0] & 7]] += 1
    if a == 947:
      B["8 key"][{1: "off", 2: "accessory", 4: "run", 8: "start"}.get(d[0] >> 4, str(d[0] >> 4))] += 1
    if a == 1072:
      B["7 dashboard set to"]["ADAPTIVE cruise" if d[4] >> 3 & 1 else "regular cruise"] += 1
print("C cruise messages sent =", N[128], "blocked =", N[192])
print("D the comma sees the car as =", W, "| comma is", "offroad" if p.get_bool("IsOffroad") else "onroad")
print("E on the screen =", T.most_common(1)[0][0] if T else "nothing")
for k in sorted(B):
  print(k, "=", ", ".join(v if len(B[k]) == 1 else "%s %d%%" % (v, 100 * n / sum(B[k].values())) for v, n in B[k].most_common()))
if not B:
  print("the car is quiet (off)")
print("--- trouble codes")
import os
import threading as t
from openpilot.starpilot.system.starview.techstream import api
from openpilot.starpilot.system.starview.techstream.session import DIAG_FLAG as F

if v is None:
  raise SystemExit("no trouble codes: the car is off")
if v > 0.5:
  raise SystemExit("no trouble codes: the car is moving")
on = [1]


def keep():
  while on:
    open(F, "w").close()
    time.sleep(2)


t.Thread(target=keep, daemon=True).start()
L = None
try:
  e = time.monotonic() + 20
  while api.pandad_running():
    if time.monotonic() > e:
      raise SystemExit("openpilot did not let go in time. Nothing was read.")
    time.sleep(0.1)
  L = api.open_panda_link()
  for n, a in (("brakes", 0x760), ("steering", 0x730)):
    try:
      r = L.request(a, None, bytes([0x19, 2, 15]))
      if not r or r[0] != 0x59:
        print(n, ": would not say", r.hex())
        continue
      c = [r[i : i + 4] for i in range(3, len(r) - 3, 4)]
      print(n, ":", len(c), "codes")
      for x in c:
        print(
          "   ",
          "PCBU"[x[0] >> 6] + "%X%X%02X:%02X" % (x[0] >> 4 & 3, x[0] & 15, x[1], x[2]),
          "NOW" if x[3] & 1 else "earlier this start" if x[3] & 2 else "old",
          "%02X" % x[3],
        )
    except Exception as z:
      print(n, ": no answer", type(z).__name__)
finally:
  on.clear()
  time.sleep(0.1)
  if L:
    L.close()
  try:
    os.unlink(F)
  except OSError:
    pass
  print("done, openpilot is coming back")
