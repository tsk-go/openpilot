"""Which idle camera message do the brakes want: one more at a time, then all of them from before a start.
SENDS idle camera messages (nothing asked in any of them) with openpilot stopped: parked only, it stops by itself out of Park.
Done Dec 30, F8 is the result. Turn "Use CAN Ignition Only" off first if it is ever run again, or the panda sends them too.
"""
# ruff: noqa: UP031

import sys
import os
import time
import threading as t

sys.path.insert(0, "/data/openpilot")
import openpilot.cereal.messaging as m
from opendbc.car.structs import CarParams
from openpilot.starpilot.system.starview.techstream import api
from openpilot.starpilot.system.starview.techstream.session import DIAG_FLAG as F

S = {"key": None, "gear": None, "v": None, "deny": None, "cc": None, "rx": 0, "echo": 0}


def see(a, d, b):
  if b == 128:
    S["echo"] += 1
  if b:
    return
  S["rx"] = time.monotonic()
  if a == 0x3B3:
    S["key"] = d[0] >> 4
  if a == 0x176:
    S["gear"] = d[3] & 15
  if a == 0x415:
    S["v"] = ((d[0] << 8) | d[1]) * 0.01
  if a == 0x213:
    S["deny"] = d[5] >> 2 & 1
  if a == 0x165:
    S["cc"] = d[1] & 7


def say(*a):
  print(*a, flush=True)


s = m.sub_sock("can", timeout=300)
e = time.monotonic() + 3
while time.monotonic() < e:
  g = m.recv_one(s)
  for f in g.can if g else []:
    see(f.address, f.dat, f.src)
if S["key"] != 4:
  raise SystemExit("Start the car first.")
if S["gear"] != 0 or S["v"] is None or S["v"] > 0.5:
  raise SystemExit("Put it in Park first.")
on = [1]


def keep():
  while on:
    open(F, "w").close()
    time.sleep(2)


t.Thread(target=keep, daemon=True).start()
P = None
n = 0


def step(want):
  global n
  x = []
  if time.monotonic() - S["rx"] < 1:
    c = n // 5 % 16
    if want > 0:
      x.append((0x186, bytes.fromhex("1408000000000000"), 0))
    if want > 1:
      x.append((0x187, bytes([0xE3 - c, 0x14, 8, 0, 0, c << 4, 1, 0]), 0))
    if want > 2 and n % 50 == 0:
      x.append((0x451, bytes.fromhex("0024100000000000"), 0))
  if x:
    try:
      P.can_send_many(x)
    except Exception:
      pass
  if n % 20 == 0:
    P.send_heartbeat(engaged=False)
  n += 1
  for a, d, b in P.can_recv():
    see(a, d, b)
  if S["key"] in (4, 8) and (S["gear"] or (S["v"] or 0) > 0.5):
    raise SystemExit("Not in Park any more. Stopped.")


def run(sec, want):
  k = time.monotonic()
  last = S["deny"]
  h = []
  while time.monotonic() - k < sec:
    q = time.monotonic()
    step(want)
    if S["deny"] != last:
      last = S["deny"]
      h.append("%.1f s: %s" % (time.monotonic() - k, "refusing" if last else "ACCEPTING"))
    time.sleep(max(0, 0.02 - (time.monotonic() - q)))
  say("  brakes", "REFUSE" if S["deny"] else "ACCEPT", "| cruise", S["cc"], "| changes:", ", ".join(h) or "none", "| sent", S["echo"])
  return S["deny"] == 0


try:
  e = time.monotonic() + 20
  while api.pandad_running():
    if time.monotonic() > e:
      raise SystemExit("openpilot did not let go in time. Nothing was sent.")
    time.sleep(0.1)
  from panda import Panda

  P = Panda()
  P.set_safety_mode(CarParams.SafetyModel.allOutput)
  say("1 of 4: nothing sent")
  run(3, 0)
  ok = False
  for i, w in enumerate(("cruise message only", "+ collision message", "+ parking brake assist message")):
    say("%d of 4: %s" % (i + 2, w))
    ok = run(12, i + 1)
    if ok:
      break
  if ok:
    say("RESULT: the brakes accept with:", w)
  else:
    say("")
    say("NOW TURN THE CAR OFF. Wait until this says so.")
    e = time.monotonic() + 120
    while S["key"] in (4, 8) and time.monotonic() - S["rx"] < 3:
      if time.monotonic() > e:
        raise SystemExit("The car stayed on. Stopped.")
      step(3)
      time.sleep(0.015)
    say("The car is off. Wait 20 seconds, then START IT and stay in Park.")
    S["key"] = None
    e = time.monotonic() + 240
    while S["key"] != 4:
      if time.monotonic() > e:
        raise SystemExit("The car was not started. Stopped.")
      step(3)
      time.sleep(0.015)
    say("Started. Watching for 25 seconds.")
    ok = run(25, 3)
    say("RESULT: after a restart with every message there from the first second, the brakes", "ACCEPT" if ok else "still REFUSE")
finally:
  on.clear()
  time.sleep(0.1)
  if P:
    P.set_safety_mode(CarParams.SafetyModel.silent)
    P.close()
  try:
    os.unlink(F)
  except OSError:
    pass
  say("done, openpilot is coming back")
