"""Steering in the last three drives. The comma's version and settings, then per drive and speed: what openpilot asked for, what was sent,
what the wheel did (medians, 1/km), how much of it to the left and right and after how long, the power steering's answer (per second:
to the command, back from the wheel, how well that fits), how often the driver held the wheel and how often a turn tighter than Ford's
message can say was wanted (0.02 1/m, 164 ft), the motor's amps, the place in the lane (ft, + too far left), swings a minute; and how
fast the wheel turns when it is far behind. Hands off the wheel only. Reads the comma's own logs, sends nothing, a few minutes.
Saves /data/forddrive/steer_report.txt.
"""
# ruff: noqa: E731, UP031

import os
import sys
import glob
import subprocess
import zstandard as z

sys.path.insert(0, "/data/openpilot")
import numpy as np
from openpilot.cereal import log
from openpilot.common.params import Params

os.nice(5)
os.makedirs("/data/forddrive", exist_ok=True)
O = []


def out(*a):
  O.append(" ".join(map(str, a)))
  print(*a, flush=True)


P = Params()


def g(k):
  try:
    v = P.get(k)
  except Exception:
    return "?"
  if isinstance(v, bytes):
    v = v.decode()
  return str(int(v)) if v not in (None, "") else "0"


v = subprocess.run(["git", "-C", "/data/openpilot", "log", "-1", "--format=%h"], capture_output=True, text=True).stdout.strip()
f = "RAMP_IMMEDIATELY" in open("/data/openpilot/opendbc_repo/opendbc/car/ford/starview_interceptor.py").read()
out(
  "comma has",
  v,
  "| new steering",
  "INSTALLED" if f else "NOT INSTALLED",
  "| controller",
  {"0": "StarPilot (default)", "1": "BluePilot Angle", "2": "BluePilot Curvature", "3": "StarPilot"}.get(g("FordPrefLateralControl"), "?"),
  "| pinion",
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
  Q = sorted((p for p in S if "/" + R + "--" in p), key=lambda p: int(p.split("/")[-2].rsplit("--", 1)[1]))[-30:]
  v = w = q = i = ask = 0.0
  com = "?"
  L = []
  Y = []
  al = {}
  last = ""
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
              x = c.dat
              if a == 0x415:
                v = ((x[0] << 8) | x[1]) * 0.01 / 3.6
              elif a == 0x7E:
                w = (((x[2] & 127) << 8) | x[3]) * 0.1 - 1600
              elif a == 0x82:
                q = x[0] * 0.0625 - 8
                i = (((x[2] & 63) << 6) | (x[3] >> 2)) * 0.05 - 64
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
                  i,
                  Y[-1] if Y else 9,
                  (x[6] >> 4) & 3,
                )
              )
        elif k == "carControl":
          ask = -e.carControl.actuators.curvature
        elif k == "initData":
          com = e.initData.gitCommit[:7]
        elif k == "drivingModelData":
          m = e.drivingModelData.laneLineMeta
          Y.append((m.leftY + m.rightY) / 2 * 3.281 if min(m.leftProb, m.rightProb) > 0.5 else 9)
        elif k == "selfdriveState":
          x = e.selfdriveState.alertText1
          if x and not x == last:
            al[x] = al.get(x, 0) + 1
          last = x
    except Exception as x:
      out("  skipped", p.split("--")[-1], repr(x)[:60])
  L = np.array(L).reshape(-1, 11)
  if (L[:, 7] == 1).sum() < 600:
    return False
  t, v, w, q, ask, k, pa, on, i, y, ra = L.T
  on = on == 1
  ang = np.abs(pa[on]).sum() > 10 * np.abs(k[on]).sum()
  out(
    "DRIVE",
    R[:8],
    "on version",
    com,
    "|",
    len(Q),
    "min, steering",
    round(on.sum() / 1200, 1),
    "min |",
    "ANGLE" if ang else "CURVATURE",
    "| ramp under 25 mph:",
    ",".join(sorted({"slow medium fast immediately".split()[int(x)] for x in ra[on & (v < 11) & (v > 1) & (np.abs(k) + np.abs(pa) > 0.001)]})),
  )
  cmd = pa / np.maximum(v, 0.5) if ang else k
  got = curv(w)
  far = np.cumsum(~on | (np.abs(q) >= 1))
  out("mph   min | asked sent did (1/km) | did/asked L R | after | answer: to back fit | hands >164ft | motor A | lane ft | swings/min")
  for lo, hi in ((3, 8), (8, 12), (12, 17), (17, 20), (20, 25), (25, 30), (30, 40), (40, 60)):
    b = on & (v * 2.237 >= lo) & (v * 2.237 < hi)
    if b.sum() < 200:
      continue
    n = np.arange(12, len(t) - 50)
    free = n[b[n] & (far[n + 6] == far[n - 12]) & (t[n + 6] - t[n - 12] < 1.2)]
    txt = "hands on the wheel all the time"
    if len(free) > 100:
      f = free
      r = lambda x: 1000 * np.median(np.abs(x))
      best = (-1, 0)
      for m in range(0, 50, 4):
        j = f[(far[f + m] == far[f - 12]) & (t[f + m] - t[f] < m * 0.05 + 0.3)]
        if len(j) > 80 and np.std(ask[j]) > 2e-5:
          best = max(best, (np.corrcoef(ask[j], got[j + m])[0, 1], m))
      m = best[1]
      j = f[far[f + m] == far[f - 12]]
      j = j[np.abs(ask[j]) < 0.02]
      s = [got[j + m][c].sum() / ask[j][c].sum() if c.sum() > 40 else float("nan") for c in (ask[j] > 0.0003, ask[j] < -0.0003)]
      X = np.stack([cmd[f - 2], got[f], np.ones(len(f))], 1)
      rate = (got[f + 5] - got[f]) / 0.25
      c, _, _, _ = np.linalg.lstsq(X, rate, rcond=None)
      fit = 1 - np.var(rate - X @ c) / max(np.var(rate), 1e-12)
      h = np.convolve(w, np.ones(5) / 5, "same") - np.convolve(w, np.ones(121) / 121, "same")
      sw = (np.sign(h[f][1:]) - np.sign(h[f][:-1]) > 1).sum() / (len(f) / 1200)
      ln = y[f][y[f] < 8]
      txt = "%.1f %.1f %.1f | %3.0f%% %3.0f%% | %.1f s | %.2f %.2f %.2f" % (
        r(ask[f]),
        r(cmd[f]),
        r(got[f]),
        100 * s[0],
        100 * s[1],
        m * 0.05,
        c[0],
        -c[1],
        fit,
      )
      end = " | %.1f | %s | %.0f" % (np.percentile(np.abs(i[f]), 90), "%+.1f (%.1f)" % (np.median(ln), np.std(ln)) if len(ln) > 60 else "-", sw)
    else:
      end = ""
    out(
      "%2d-%2d %4.1f | %s | %3.0f%% %3.0f%%%s"
      % (lo, hi, b.sum() / 1200, txt, 100 * (np.abs(q[b]) > 1).mean(), 100 * (np.abs(ask[b]) > 0.02).mean(), end)
    )
  out("how fast the wheel turns when it is more than 20 degrees behind (deg/s: half the time, 1 in 10)")
  for lo, hi in ((3, 8), (8, 12), (12, 17), (17, 25)):
    j = np.arange(14, len(t) - 12)
    j = j[on[j] & (v[j] * 2.237 >= lo) & (v[j] * 2.237 < hi) & (far[j + 11] == far[j - 8]) & (np.abs(cmd[j - 2] - got[j]) > 0.007)]
    if len(j) > 20:
      x = (got[j + 10] - got[j]) * np.sign(cmd[j - 2] - got[j]) * 2912 / 0.5
      out("%2d-%2d mph: %.0f, %.0f" % (lo, hi, np.median(x), np.percentile(x, 90)))
  if al:
    out("screen:", ", ".join("%s x%d" % x for x in sorted(al.items(), key=lambda x: -x[1])[:8]))
  return True


n = 0
for R in A[:7]:
  if study(R):
    n += 1
  if n == 3:
    break
out("ALL DONE")
open("/data/forddrive/steer_report.txt", "w").write(chr(10).join(O))
