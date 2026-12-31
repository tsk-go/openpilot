"""Does the dashboard follow the camera's "adaptive / normal cruise" bit (0x18A), with cruise off and on, and over a new start.
SENDS idle camera messages (nothing asked in any of them) with openpilot stopped: parked only, it stops by itself out of Park.
Done Dec 30, F10 is the result. Raw messages in /data/forddrive/dash.can.gz.
"""
# ruff: noqa: UP031

import sys
import os
import time
import gzip
import struct
import threading as t

sys.path.insert(0, "/data/openpilot")
from opendbc.car.structs import CarParams
import openpilot.cereal.messaging as m

os.makedirs("/data/forddrive", exist_ok=True)
from openpilot.starpilot.system.starview.techstream import api
from openpilot.starpilot.system.starview.techstream.session import DIAG_FLAG as F

M = time.monotonic
S = {"key": None, "gear": None, "v": 0, "cc": None, "rx": 0, "dash": None, "no": None, "deny": None}
P = None
Z = None
n = 0
H = []
K = [0]
A = bytes.fromhex("0000000010000000")
B = bytes(8)
C = bytes.fromhex("0020100132000000")
W = {None: "nothing", A: "ADAPTIVE", B: "regular", C: "a real camera"}


def say(*a):
  print(*a, flush=True)


def see(a, d, b):
  if Z:
    Z.write(struct.pack("<QHBB", int(M() * 1e6), a, b, len(d)) + bytes(d))
  if b:
    return
  S["rx"] = M()
  if a == 0x3B3:
    S["key"] = d[0] >> 4
  if a == 0x176:
    S["gear"] = d[3] & 15
  if a == 0x165:
    S["cc"] = d[1] & 7
  if a == 0x415:
    S["v"] = ((d[0] << 8) | d[1]) * 0.01
  if a == 0x213:
    S["deny"] = d[5] >> 2 & 1
  if a == 0x430:
    x = "ADAPTIVE" if d[4] >> 3 & 1 else "regular"
    if x != S["dash"]:
      H.append("%.1f %s" % (M() - K[0], x))
    S["dash"] = x
    S["no"] = d[0] >> 7


def step(f):
  global n
  q = M()
  try:
    if f is not None and n % 10 == 0 and q - S["rx"] < 1:
      P.can_send_many([(0x18A, f, 0)])
  except Exception:
    pass
  if n % 20 == 0:
    P.send_heartbeat(engaged=False)
  n += 1
  for a, d, b in P.can_recv():
    see(a, d, b)
  if S["key"] in (4, 8) and (S["gear"] or S["v"] > 0.5):
    raise SystemExit("Not in Park any more. Stopped.")
  if S["cc"] in (4, 5):
    raise SystemExit("Cruise got set. Stopped.")
  time.sleep(max(0, 0.02 - (M() - q)))


def show(w):
  say(
    "  %-34s dashboard = %s%s, cruise %s, brakes %s   (%s)"
    % (
      w,
      S["dash"],
      ", DENIES" if S["no"] else "",
      ["off", "DENIED", "standby denied", "on"][S["cc"] or 0],
      "REFUSE" if S["deny"] else "accept",
      ", ".join(H) or "no change",
    )
  )


def run(sec, f, w=None):
  H.clear()
  K[0] = M()
  e = M() + sec
  while M() < e:
    step(f)
  show(w or "camera says " + W[f])


def wait(sec, f, ok, msg):
  e = M() + sec
  while not ok():
    if M() > e:
      raise SystemExit(msg)
    step(f)


s = m.sub_sock("can", timeout=300)
o = m.sub_sock("sendcan", timeout=100)
X = {}
e = M() + 4
while M() < e:
  g = m.recv_one(s)
  for f in g.can if g else []:
    see(f.address, f.dat, f.src)
  for g in m.drain_sock(o):
    for f in g.sendcan:
      if f.address == 0x18A:
        X[f.dat.hex()] = X.get(f.dat.hex(), 0) + 1
say("openpilot tells the dashboard:", X or "nothing")
if S["key"] not in (None, 4):
  raise SystemExit("Start the car, wait 20 seconds, then run this again.")
show("with openpilot")
on = [1]


def keep():
  while on:
    open(F, "w").close()
    time.sleep(2)


t.Thread(target=keep, daemon=True).start()
try:
  e = M() + 20
  while api.pandad_running():
    if M() > e:
      raise SystemExit("openpilot did not let go in time. Nothing was sent.")
    time.sleep(0.1)
  from panda import Panda

  P = Panda()
  P.set_safety_mode(CarParams.SafetyModel.allOutput)
  Z = gzip.open("/data/forddrive/dash.can.gz", "wb", 1)
  say("PART 1 of 2, just wait")
  for f, z in ((None, 5), (A, 8), (B, 8), (A, 8), (C, 8)):
    run(z, f)
  say("PART 2 of 2")
  say()
  say("*****  TURN THE CAR OFF  *****")
  say()
  wait(180, A, lambda: S["key"] not in (4, 8) or M() - S["rx"] > 3, "The car stayed on. Stopped.")
  say("*****  Car is off. Count to 20, then START IT, stay in Park  *****")
  say()
  S["key"] = None
  wait(300, A, lambda: S["key"] in (4, 8), "The car was not started. Stopped.")
  run(15, A, "new start, camera says ADAPTIVE")
  say()
  say("*****  PRESS THE CRUISE ON BUTTON ONCE  *****")
  say()
  c = S["cc"]
  H.clear()
  K[0] = M()
  e = M() + 40
  while S["cc"] == c and M() < e:
    step(A)
  if S["cc"] == c:
    say("  (no press seen)")
  run(6, A, "after the button, ADAPTIVE")
  run(8, B, "after the button, regular")
  run(8, A, "after the button, ADAPTIVE")
  run(8, None, "after the button, nothing")
  say("ALL DONE")
finally:
  on.clear()
  time.sleep(0.1)
  if Z:
    Z.close()
  if P:
    P.set_safety_mode(CarParams.SafetyModel.silent)
    P.close()
  try:
    os.unlink(F)
  except OSError:
    pass
  say("openpilot is coming back")
