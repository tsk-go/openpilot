"""Steering in the last two drives: which method was sent, how much of it the car did (all, left, right) and after how long, by
speed, how often the driver helped, how often the model wanted a tighter turn than Ford's message can say (0.02 1/m, 164 ft), and
where in the lane it drove. Hands off the wheel only, but for the "you help" column. Reads the comma's own logs, sends nothing.
"""
# ruff: noqa: UP031

import os
import sys
import glob
import zstandard as z

sys.path.insert(0, "/data/openpilot")
import numpy as np
from openpilot.cereal import log
from openpilot.common.params import Params

os.nice(10)
P = Params()


def g(k):
  try:
    v = P.get(k)
  except Exception:
    return "?"
  if isinstance(v, bytes):
    v = v.decode()
  return str(int(v)) if v not in (None, "") else "0"


print(
  "Ford Controller:",
  {"0": "StarPilot Controller (never picked)", "1": "BluePilot Angle", "2": "BluePilot Curvature", "3": "StarPilot Controller"}.get(
    g("FordPrefLateralControl"), "?"
  ),
  "| Use Pinion Yaw Sensor:",
  "on" if g("FordPrefSteerAngleCurvature") == "1" else "OFF",
)
S = sorted(glob.glob("/data/media/0/realdata/*--*/rlog.zst"), key=os.path.getmtime)
A = []
for p in S[::-1]:
  r = p.split("/")[-2].rsplit("--", 1)[0]
  if r not in A:
    A.append(r)


def curv(a):
  return np.tan(np.radians(a) / 16.8) / 3.025


def study(R):
  Q = sorted((p for p in S if "/" + R + "--" in p), key=lambda p: int(p.split("/")[-2].rsplit("--", 1)[1]))[-40:]
  print("drive", R, len(Q), "minutes, reading", flush=True)
  v = w = q = ask = 0.0
  L = []
  Y = []
  deny = 0
  for p in Q:
    try:
      d = z.ZstdDecompressor().stream_reader(open(p, "rb"), read_across_frames=True).read()
      for e in log.Event.read_multiple_bytes(d):
        try:
          k = e.which()
        except Exception:
          continue
        if k == "can":
          for c in e.can:
            a, s = c.address, c.src
            if s == 0:
              if a == 0x415:
                x = c.dat
                v = ((x[0] << 8) | x[1]) * 0.01 / 3.6
              elif a == 0x7E:
                x = c.dat
                w = (((x[2] & 127) << 8) | x[3]) * 0.1 - 1600
              elif a == 0x82:
                q = c.dat[0] * 0.0625 - 8
              elif a == 0x3CC:
                deny = c.dat[0] >> 6 & 1
            elif s == 128 and a == 0x3D3:
              x = c.dat
              L.append(
                (
                  e.logMonoTime / 1e9,
                  v,
                  w,
                  q,
                  ask,
                  ((x[0] << 3) | (x[1] >> 5)) * 2e-5 - 0.02,
                  ((x[3] << 3) | (x[4] >> 5)) * 0.0005 - 0.5,
                  (x[4] >> 2) & 7,
                  deny,
                )
              )
        elif k == "carControl":
          ask = -e.carControl.actuators.curvature
        elif k == "drivingModelData":
          m = e.drivingModelData.laneLineMeta
          if min(m.leftProb, m.rightProb) > 0.5 and v > 4 and L and L[-1][7] == 1:
            Y.append((m.leftY + m.rightY) / 2 * 3.281)
    except Exception as x:
      print("  skipped", p.split("--")[-1], repr(x)[:60])
  L = np.array(L).reshape(-1, 9)
  on = L[:, 7] == 1
  if on.sum() < 1200:
    return False
  t, v, w, q, ask, k, pa, on, deny = L.T
  on = on == 1
  ang = np.abs(pa[on]).sum() > 10 * np.abs(k[on]).sum()
  print(
    "openpilot steered %.0f of %.0f minutes, method: %s, denied by the power steering %.0f%%"
    % (on.sum() / 1200, len(t) / 1200, "ANGLE" if ang else "CURVATURE", 100 * deny[on].mean())
  )
  cmd = pa / np.maximum(v, 0.5) if ang else k
  got = curv(w)
  bad = ~on | (np.abs(q) >= 1)
  far = np.cumsum(bad)
  print("mph      min  car does  left right  after   you help  too tight  held back")
  for lo, hi in ((3, 8), (8, 12), (12, 17), (17, 20), (20, 25), (25, 30), (30, 35), (35, 45), (45, 60), (60, 85)):
    b = on & (v * 2.237 >= lo) & (v * 2.237 < hi)
    if b.sum() < 200:
      continue
    best = None
    for n in range(2, 50, 4):
      i = np.arange(10, len(t) - n)
      i = i[b[i] & (far[i + n] == far[i - 10]) & (t[i + n] - t[i] < n * 0.05 + 0.3)]
      if len(i) < 150 or np.std(cmd[i]) < 2e-5:
        continue
      c = np.corrcoef(cmd[i], got[i + n])[0, 1]
      if best is None or c > best[0]:
        best = (c, n, i)
    txt = "   (your hands were on it)   "
    if best:
      c, n, i = best
      x, y = cmd[i], got[i + n]
      side = [y[m].sum() / x[m].sum() if m.sum() > 40 else float("nan") for m in (x > 0.0003, x < -0.0003)]
      txt = "%5.0f%%   %4.0f%% %4.0f%%  %.1f s" % (100 * (x * y).sum() / (x * x).sum(), 100 * side[0], 100 * side[1], n * 0.05)
    print(
      "%2d-%2d  %5.1f  %s   %5.0f%%     %5.0f%%     %5.0f%%"
      % (
        lo,
        hi,
        b.sum() / 1200,
        txt,
        100 * (np.abs(q[b]) > 1).mean(),
        100 * (np.abs(ask[b]) > 0.02).mean(),
        100 * ((np.abs(cmd - ask) > 0.5 * np.abs(ask)) & (np.abs(ask) > 0.0005) & (np.abs(ask) < 0.02))[b].mean(),
      )
    )
  if len(Y) > 100:
    print(
      "in the lane: %+.1f ft from the middle (+ = too far left), mostly between %+.1f and %+.1f"
      % (np.median(Y), np.percentile(Y, 10), np.percentile(Y, 90))
    )
  return True


n = 0
for R in A[:6]:
  if study(R):
    n += 1
  else:
    print("  openpilot hardly steered in this one")
  if n == 2:
    break
print("ALL DONE")
