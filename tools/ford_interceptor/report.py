"""After a drive: what openpilot asked of gas and brake, what the car did, and why each stretch ended. Takes the newest drive in
which openpilot had them. Reads the comma's own logs, sends nothing, a few minutes.
Saves /data/forddrive/report.txt (all of what it prints) and report.csv (10 times a second, while openpilot had gas and brake).
"""
# ruff: noqa: C408, UP031

import os
import sys
import glob
import zstandard as z

sys.path.insert(0, "/data/openpilot")
from openpilot.cereal import log

os.nice(10)
os.makedirs("/data/forddrive", exist_ok=True)
O = []


def out(*a, **k):
  O.append(" ".join(map(str, a)))
  print(*a, **k)


S = sorted(glob.glob("/data/media/0/realdata/*--*/rlog.zst"), key=os.path.getmtime)
A = []
for p in S[::-1]:
  r = p.split("/")[-2].rsplit("--", 1)[0]
  if r not in A:
    A.append(r)
s0 = dict(v=0, set=0, en=0, la=0, ask=0, got=0, brk=0, gas=0, act=0, deny=0, eng=0, cc=0, lead=0, rq=0, al="", f=0)


def ev(t, *a):
  E.append((t, " ".join(map(str, a))))


def cl(t):
  return "%d:%04.1f" % (t // 60, t % 60)


def put(t, k, v, say=None):
  if s[k] != v:
    s[k] = v
    if say:
      ev(t, say)


for R in A[:4]:
  s = dict(s0)
  T = None
  nx = 0
  D = []
  E = []
  Q = sorted((p for p in S if "/" + R + "--" in p), key=lambda p: int(p.split("/")[-2].rsplit("--", 1)[1]))
  out("drive", R, len(Q), "minutes, reading", flush=True)
  for p in Q:
    try:
      d = z.ZstdDecompressor().stream_reader(open(p, "rb"), read_across_frames=True).read()
      for e in log.Event.read_multiple_bytes(d):
        try:
          w = e.which()
        except Exception:
          continue
        if T is None:
          T = e.logMonoTime
        t = (e.logMonoTime - T) / 1e9
        if w == "can":
          for c in e.can:
            if c.src:
              continue
            x = c.dat
            if c.address == 0x213:
              put(t, "act", x[5] >> 3 & 1)
              y = x[5] >> 2 & 1
              put(t, "deny", y, "car: brakes REFUSE" if y else "car: brakes accept")
            elif c.address == 0x165:
              s["eng"] = x[0] & 7
        elif w == "sendcan":
          for c in e.sendcan:
            if c.address == 0x186:
              s["rq"] = c.dat[6] >> 7
        elif w == "carState":
          c = e.carState
          s["v"] = c.vEgo * 2.237
          s["set"] = c.cruiseState.speed * 2.237
          s["got"] = c.aEgo
          put(t, "brk", int(c.brakePressed), "driver: BRAKE" if c.brakePressed and s["en"] else None)
          put(t, "gas", int(c.gasPressed), "driver: gas" if c.gasPressed and s["en"] else None)
          put(t, "f", int(c.accFaulted), "CRUISE FAULT" if c.accFaulted else "cruise fault gone")
          y = int(c.cruiseState.enabled)
          put(t, "en", y, ("SET at %.0f mph, set speed %.0f" % (s["v"], s["set"])) if y else "cruise off at %.0f mph" % s["v"])
        elif w == "carControl":
          s["la"] = int(e.carControl.longActive)
          s["ask"] = e.carControl.actuators.accel
        elif w == "radarState":
          l = e.radarState.leadOne
          s["lead"] = l.dRel if l.present else 0
        elif w == "selfdriveState":
          y = " / ".join(q for q in (e.selfdriveState.alertText1, e.selfdriveState.alertText2) if q)
          put(t, "al", y, "screen: " + y if y else None)
        if t >= nx:
          nx = t + 0.1
          if s["la"]:
            D.append((t, s["v"], s["set"], s["ask"], s["got"], s["rq"], s["act"], s["lead"], s["brk"], s["gas"]))
    except Exception as x:
      ev(nx, "log", p.split("--")[-1], repr(x)[:80])
  if D:
    break
  out("  no gas and brake in this one")
with open("/data/forddrive/report.csv", "w") as f:
  f.write("t,v,set,ask,got,brake_asked,brake_on,lead_m,driver_brake,driver_gas" + chr(10))
  for r in D:
    f.write(",".join("%.2f" % q for q in r) + chr(10))
out("openpilot had gas and brake for %.0f seconds" % (len(D) / 10))
for t, x in E:
  out(cl(t), x)


def mean(q):
  return sum(q) / len(q)


def same(n, ok):
  a = [
    (D[i][3], D[i + 5][4], D[i + 5][5], D[i + 5][6])
    for i in range(len(D) - 5)
    if ok(D[i][3]) and D[i + 5][0] - D[i][0] < 0.8 and not any(r[8] or r[9] for r in D[i : i + 6])
  ]
  if len(a) > 5:
    out(
      "%-14s %4.0f s, asked %+.2f, got %+.2f, brakes asked %d%%, car says braking %d%%"
      % (n, len(a) / 10, mean([q[0] for q in a]), mean([q[1] for q in a]), 100 * mean([q[2] for q in a]), 100 * mean([q[3] for q in a]))
    )


same("hard slowing", lambda q: q < -1)
same("slowing", lambda q: -1 <= q < -0.3)
same("steady", lambda q: -0.3 <= q <= 0.3)
same("speeding up", lambda q: q > 0.3)
k = max(10, len(D) // 110)
out("time   mph set  asked  got  brakes lead(ft)")
for r in D[::k]:
  out(
    "%6s %3.0f %3.0f %+5.2f %+5.2f  %s%s  %s%s"
    % (
      cl(r[0]),
      r[1],
      r[2],
      r[3],
      r[4],
      "ask " if r[5] else "-   ",
      "ON" if r[6] else "- ",
      "%.0f" % (r[7] * 3.281) if r[7] else "-",
      " DRIVER" if r[8] or r[9] else "",
    )
  )
out("ALL DONE, saved in /data/forddrive/report.txt and report.csv")
with open("/data/forddrive/report.txt", "w") as f:
  f.write(chr(10).join(O) + chr(10))
