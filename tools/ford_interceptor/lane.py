"""Why a lane change did or didn't start, each time the turn signal was on in the last 10 minutes (or as many as given: lane.py 20): the
settings, the speed, how long the signal was on, the blind spot, how sure the driving model is of the two lines an automatic one needs
(openpilot/starpilot/lateral/adjacent_lane_evidence.py) and how wide that lane is. Reads the recordings only. No VIN, no places.
"""

# ruff: noqa: UP031
import sys

sys.path.insert(0, "/data/openpilot")
import os
import glob
import datetime
import collections
import zstandard as z
from openpilot.cereal import log

os.nice(5)
MIN = int(sys.argv[1]) if len(sys.argv) > 1 else 10
PIECE = 4 << 20


def events(path):
  """The recording's messages, never more than a few MB of it unpacked."""
  with open(path, "rb") as f:
    source = z.ZstdDecompressor().stream_reader(f, read_across_frames=True) if path.endswith(".zst") else f
    left = b""
    while True:
      new = source.read(PIECE)
      left += new
      at = 0
      while at + 8 <= len(left):
        n = int.from_bytes(left[at : at + 4], "little") + 1
        head = (4 + 4 * n + 7) // 8 * 8
        if n > 512:
          raise ValueError("not a recording")
        if at + head > len(left):
          break
        size = head + 8 * sum(int.from_bytes(left[at + 4 + 4 * i : at + 8 + 4 * i], "little") for i in range(n))
        if at + size > len(left):
          break
        at += size
      if at:
        yield from log.Event.read_multiple_bytes(left[:at])
      left = left[at:]
      if not new:
        return


try:
  from openpilot.common.params import Params
  from openpilot.starpilot.lateral.lane_change_preferences import KEY, decode

  raw = Params().get(KEY)
  raw = raw if isinstance(raw, (bytes, type(None))) else str(raw).encode()
  p = decode(raw) if raw else None
  if p is None:
    print("settings: never changed (automatic lane changes OFF), or not readable")
  else:
    print("settings: lane changes %s | automatic %s | needs cruise %s | delay %.1f s | from %.0f mph | lane at least %.1f ft | one per signal %s" % (
      "on" if p.enabled else "OFF", "ON" if p.auto_lane_change else "OFF", "YES" if p.auto_requires_cruise else "no", p.auto_delay_s,
      max(p.minimum_speed_mps * 2.237, 20.0 if p.turn_signal_guidance else 5.0), p.minimum_lane_width_m / 0.3048, "yes" if p.one_per_signal else "no"))
except Exception as x:
  print("settings: not readable", repr(x)[:120])

R = "/data/media/0/realdata/"
S = sorted((os.path.getmtime(p), p) for p in glob.glob(R + "*--*/rlog.zst"))
S = [p for t, p in S if t > S[-1][0] - 60 * MIN]
W, cs, cc, now, state = 0, None, None, None, "off"


def clock(t):
  return datetime.datetime.fromtimestamp((t + W) / 1e9).strftime("%H:%M:%S")


def done():
  """What there is to say about one signal"""
  n = max(now["n"], 1)
  side = "LEFT" if now["side"] < 0 else "RIGHT"
  print("%s %s signal on for %.1f s, %.0f - %.0f mph, cruise %s" % (clock(now["t"]), side, (now["last"] - now["t"]) / 1e9, now["v"][0], now["v"][1],
                                                                 "on" if now["cruise"] else "off"))
  print("   steps:", " > ".join(now["steps"]) or "none", "| steering on %d %%" % (100 * now["lat"] / n), "| blind spot taken %d %%" % (100 * now["blind"] / n),
        "| pushed the wheel that way:", "yes" if now["push"] else "no")
  print("   line beside us: %d %% sure at best, line beyond: %d %% (both need 70) | lane there %.1f ft wide | both good enough %.1f s in a row" % (
    100 * now["inner"], 100 * now["outer"], now["wide"], now["run"]))


for p in S:
  try:
    for e in events(p):
      w = e.which()
      if w == "initData":
        W = e.initData.wallTimeNanos - e.logMonoTime
      elif w == "clocks":
        W = e.clocks.wallTimeNanos - e.logMonoTime
      elif w == "carState":
        cs = e.carState
      elif w == "carControl":
        cc = e.carControl
      elif w == "modelV2" and cs is not None:
        m, t = e.modelV2, e.logMonoTime
        side = int(cs.rightBlinker) - int(cs.leftBlinker)
        if now and (side != now["side"] or t - now["last"] > 1e9):
          done()
          now = None
        if side:
          v = cs.vEgo * 2.237
          if not now:
            now = collections.defaultdict(float, t=t, side=side, v=[v, v], steps=[], good=0.0)
          now["last"], now["v"] = t, [min(v, now["v"][0]), max(v, now["v"][1])]
          now["n"] += 1
          now["lat"] += bool(cc is not None and cc.latActive)
          now["cruise"] = now["cruise"] or bool(cs.cruiseState.enabled)
          now["blind"] += bool(cs.leftBlindspot if side < 0 else cs.rightBlindspot)
          now["push"] = now["push"] or bool(cs.steeringPressed and cs.steeringTorque * side < 0)
          step = str(m.meta.laneChangeState)
          if step != "off" and (not now["steps"] or now["steps"][-1] != step):
            now["steps"].append(step)
          inner, outer = (1, 0) if side < 0 else (2, 3)
          a, b = m.laneLineProbs[inner], m.laneLineProbs[outer]
          now["inner"], now["outer"] = max(a, now["inner"]), max(b, now["outer"])
          now["good"] = now["good"] + 0.05 if min(a, b) >= 0.7 else 0.0
          now["run"] = max(now["run"], now["good"])
          if min(a, b) >= 0.3:
            now["wide"] = abs(m.laneLines[outer].y[0] - m.laneLines[inner].y[0]) / 0.3048
  except Exception as x:
    print("   (file cut off: %s)" % repr(x)[:60])
if now:
  done()
print("END")
