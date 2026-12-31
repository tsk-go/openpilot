"""A whole start of the car, from the key on, with times: brakes, cruise, engine computer, what the panda and openpilot send.
Begin with the car OFF. Listens only; keeps the raw messages in /data/forddrive/start.can.gz, then runs check.py.
"""
# ruff: noqa: UP031

import sys
import os
import time
import struct
import gzip

sys.path.insert(0, "/data/openpilot")
import openpilot.cereal.messaging as m
from openpilot.common.params import Params

D = "/data/forddrive/"
os.makedirs(D, exist_ok=True)
s = m.sub_sock("can", timeout=300)
O = [(m.sub_sock(n, timeout=100), n) for n in ("sendcan", "pandaStates", "selfdriveState")]
BT = {
  8: "cancel",
  9: "limiter",
  10: "limiter off",
  11: "gap +",
  12: "gap -",
  16: "on/off/cancel",
  17: "off/cancel",
  20: "DENY",
  21: "cancel/resume",
  24: "off",
  25: "resume",
  26: "set",
  27: "set +",
  28: "set -",
  29: "resume +",
  30: "resume -",
  31: "on",
  32: "gap",
  37: "on (cc)",
  38: "on/off (cc)",
  39: "on/off/cancel (cc)",
  40: "lane",
}
L = {}
K = None
key = None


def put(n, v, t):
  if L.get(n) == v:
    return
  L[n] = v
  if K is not None:
    print("%6.2f  %s: %s" % (t - K, n, v), flush=True)


def can(t, f, z):
  global key
  a, d, b = f.address, f.dat, f.src
  z.write(struct.pack("<QHBB", int(t * 1e6), a, b, len(d)) + d)
  if b == 128 and a in (0x186, 0x187, 0x451):
    H[a] = t
    put("panda sends %x" % a, "yes", t)
  if b:
    return
  if a == 0x3B3:
    key = d[0] >> 4
  if a == 0x213:
    put("brakes", "REFUSE" if d[5] >> 2 & 1 else "accept", t)
    put("brakes disabled", (d[5] >> 4 & 1, d[4] & 1, d[5] >> 7), t)
  if a == 0x165:
    put("cruise", ["off", "DENIED", "standby denied", "standby", "ACTIVE", "ACTIVE", "6", "7"][d[1] & 7], t)
    put("engine", ["normal", "waiting", "NOT ALLOWED", "3", "4", "5", "6", "7"][d[0] & 7], t)
  if a == 0x83:
    put("buttons", "+".join(BT[i] for i in BT if d[i // 8] >> (i % 8) & 1) or "none", t)
  if a == 0x176:
    put("gear", d[3] & 15, t)


def loop(sec, z, until=None):
  e = time.monotonic() + sec
  while time.monotonic() < e:
    g = m.recv_one(s)
    t = time.monotonic()
    if g:
      t = g.logMonoTime / 1e9
      for f in g.can:
        can(t, f, z)
    for a in list(H):
      if t - H[a] > 0.3:
        put("panda sends %x" % a, "STOPPED", t)
        del H[a]
    for q, n in O:
      x = m.recv_one_or_none(q)
      if not x:
        continue
      if n == "sendcan":
        for f in x.sendcan:
          if f.address in (0x186, 0x3D3):
            put("openpilot sends %x" % f.address, "yes", x.logMonoTime / 1e9)
      elif n == "pandaStates" and len(x.pandaStates):
        put("panda mode", str(x.pandaStates[0].safetyModel), x.logMonoTime / 1e9)
      elif n == "selfdriveState":
        put("screen", x.selfdriveState.alertText1 or "-", x.logMonoTime / 1e9)
    if until and until():
      return True


H = {}
with gzip.open(D + "start.can.gz", "wb", 1) as z:
  loop(2, z)
  if key in (4, 8):
    raise SystemExit("Turn the car OFF first, count to 20, then run this again.")
  print("START THE CAR NOW, stay in Park", flush=True)
  key = None
  if not loop(300, z, lambda: key in (4, 8)):
    raise SystemExit("The car was not started.")
  K = time.monotonic()
  print("  0.00  key on, wait 45 seconds. Right now:", ", ".join("%s = %s" % i for i in L.items()), flush=True)
  loop(45, z)
  print("PRESS THE CRUISE ON BUTTON, 3 times, slowly", flush=True)
  loop(20, z)
print("known as the police car:", end=" ")
from opendbc.car.structs import car

r = Params().get("CarParams")
print(m.log_from_bytes(r, car.CarParams).radarUnavailable if r else "no car yet", flush=True)
os.system("python3 " + os.path.join(os.path.dirname(os.path.abspath(__file__)), "check.py"))
