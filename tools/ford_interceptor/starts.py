"""How early must the camera messages be there, and how long may they pause: three starts of the car.
SENDS idle camera messages (nothing asked in any of them) with openpilot stopped: parked only, it stops by itself out of Park.
Done Dec 30, F8 is the result. Same note as brakes.py about "Use CAN Ignition Only".
"""
# ruff: noqa: UP031

import sys
import os
import time
import threading as t

sys.path.insert(0, "/data/openpilot")
from opendbc.car.structs import CarParams
from openpilot.starpilot.system.starview.techstream import api
from openpilot.starpilot.system.starview.techstream.session import DIAG_FLAG as F

M = time.monotonic
S = {"key": None, "gear": None, "v": None, "deny": None, "cc": None, "rx": 0, "abs": None}
P = None
n = 0
H = []
K = [0]


def say(*a):
  print(*a, flush=True)


def see(a, d, b):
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
    if S["abs"] is None:
      S["abs"] = M()
  if a == 0x213:
    y = d[5] >> 2 & 1
    if y != S["deny"]:
      H.append("%.1f %s" % (M() - K[0], "REFUSE" if y else "accept"))
    S["deny"] = y


def step(want):
  global n
  q = M()
  x = []
  if q - S["rx"] < 1 and S["key"] in (4, 8):
    c = n // 5 % 16
    if want > 0:
      x.append((0x186, bytes.fromhex("1408000000000000"), 0))
    if want > 1:
      x.append((0x187, bytes([0xE3 - c, 0x14, 8, 0, 0, c << 4, 1, 0]), 0))
    if want > 1 and n % 50 == 0:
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
  time.sleep(max(0, 0.02 - (M() - q)))


def run(sec, want):
  e = M() + sec
  while M() < e:
    step(want)


def restart(want):
  if S["key"] in (4, 8):
    say("TURN THE CAR OFF")
    e = M() + 180
    while S["key"] in (4, 8) and M() - S["rx"] < 3:
      if M() > e:
        raise SystemExit("The car stayed on. Stopped.")
      step(want)
  say("Car is off. Count to 20, then START IT, stay in Park")
  e = M() + 300
  S.update(key=None, deny=None, abs=None, cc=None)
  while S["key"] not in (4, 8):
    if M() > e:
      raise SystemExit("The car was not started. Stopped.")
    if M() - S["rx"] > 1:
      S.update(deny=None, abs=None)
    step(want)
  K[0] = M()
  H.clear()
  if S["deny"] is not None:
    H.append("0 %s" % ("REFUSE" if S["deny"] else "accept"))


def show(w):
  say(
    " ", w, "| now", "REFUSE" if S["deny"] else "ACCEPT", "| cruise", S["cc"], "| brakes awake %.1f s" % ((S["abs"] or 0) - K[0]), "|", ", ".join(H)
  )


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
  run(2, 0)
  say("PART 1 of 3")
  w = 1
  restart(w)
  run(20, w)
  show("cruise message alone")
  if S["deny"]:
    w = 2
    say("PART 1 again, with all three messages")
    restart(w)
    run(20, w)
    show("all three messages")
  say("PART 2 of 3, just wait")
  if S["deny"]:
    say("  skipped")
  else:
    for g in (0.3, 0.6, 1, 1.5, 2, 3, 5, 8):
      H.clear()
      K[0] = M()
      run(g, 0)
      run(4, w)
      show("silent for %.1f s" % g)
      if S["deny"] or H:
        break
    if S["deny"]:
      run(10, w)
      show("10 s later")
  say("PART 3 of 3")
  restart(0)
  e = M() + 30
  while M() < e and not (S["deny"] and M() - K[0] > 5):
    step(0)
  show("nothing sent")
  run(10, w)
  show("then 10 s of messages")
  say("ALL DONE")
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
  say("openpilot is coming back")
