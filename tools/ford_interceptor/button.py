"""Does the cruise button work: what the car and openpilot make of three presses. Car on, in Park, ~30 s, listens only."""
# ruff: noqa: UP031

import sys
import time

sys.path.insert(0, "/data/openpilot")
import openpilot.cereal.messaging as m

s = m.sub_sock("can", timeout=300)
O = [(m.sub_sock(n, timeout=100), n) for n in ("carState", "selfdriveState")]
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
  37: "cruise on",
  38: "cruise on/off",
  39: "cruise on/off/cancel",
  40: "lane",
}
L = {}
go = None


def put(n, v):
  if L.get(n) == v:
    return
  L[n] = v
  if go:
    print("  %5.1f  %s: %s" % (time.monotonic() - go, n, v), flush=True)


def look(sec):
  e = time.monotonic() + sec
  while time.monotonic() < e:
    g = m.recv_one(s)
    for f in g.can if g else []:
      a, d = f.address, f.dat
      if f.src:
        continue
      if a == 0x3B3:
        put("key", d[0] >> 4)
      if a == 0x176:
        put("gear", "Park" if d[3] & 15 == 0 else "NOT PARK")
      if a == 0x213:
        put("brakes", "REFUSE" if d[5] >> 2 & 1 else "accept")
      if a == 0x165:
        put("car cruise", ["off", "DENIED", "standby denied", "ON, ready", "ACTIVE", "ACTIVE", "6", "7"][d[1] & 7])
        put("engine", ["normal", "waiting", "NOT ALLOWED", "3", "4", "5", "6", "7"][d[0] & 7])
      if a == 0x83:
        put("button", "+".join(BT[i] for i in BT if d[i // 8] >> (i % 8) & 1) or "-")
    for q, n in O:
      x = m.recv_one_or_none(q)
      if not x:
        continue
      if n == "carState":
        c = x.carState
        put(
          "openpilot sees cruise",
          "FAULT"
          if c.accFaulted
          else ("engaged" if c.cruiseState.enabled else "on" if c.cruiseState.available else "off")
          + (", regular" if c.cruiseState.nonAdaptive else ", adaptive"),
        )
      else:
        put("screen", x.selfdriveState.alertText1 or "-")


look(3)
if L.get("key") != 4:
  raise SystemExit("Start the car, wait 20 seconds, then run this again.")
if L.get("gear") != "Park":
  raise SystemExit("Put it in Park first.")
print("Before:", ", ".join("%s = %s" % i for i in L.items() if i[0] not in ("key", "gear")))
print(
  "\n\n*******  PRESS THE CRUISE ON BUTTON NOW, 3 TIMES, SLOWLY  *******\n*******          you have 25 seconds, stay in Park       *******\n",
  flush=True,
)
go = time.monotonic()
look(25)
go = None
print("\nAfter:", ", ".join("%s = %s" % i for i in L.items() if i[0] not in ("key", "gear")))
print("ALL DONE")
