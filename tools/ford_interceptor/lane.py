"""Why a lane change did or didn't start, each time the turn signal was on in the last 10 minutes (or as many as given: lane.py 20): what
openpilot itself was waiting for and for how long, the steps with their times, and how far the car moved over once it had started. Reads
the recordings only. No VIN, no places.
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
from statistics import median

from openpilot.common.params import Params
from openpilot.starpilot.lateral.adjacent_lane_evidence import LaneEvidence, adjacent_lane_evidence
from openpilot.starpilot.lateral.lane_change_preferences import effective, read_saved
from openpilot.starpilot.lateral.lane_change_status_wire import decode
from openpilot.starpilot.lateral.signal_turn import forecast_turn, slowing_signal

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


STEPS = {"laneChangeStarting": "STARTED", "laneChangeFinishing": "finishing", "off": "over", "preLaneChange": "ready"}

saved = read_saved(Params())
P = effective(saved)
LOW = max(P.minimum_speed_mps * 2.237, 20.0 if P.turn_signal_guidance else 5.0)
print("settings now%s: lane changes %s | automatic %s | needs cruise %s | delay %.1f s | from %.0f mph | lane at least %.1f ft | one per signal %s" % (
  "" if saved.valid else " (not readable, these are the standard ones)", "on" if P.enabled else "OFF", "ON" if P.auto_lane_change else "OFF",
  "YES" if P.auto_requires_cruise else "no", P.auto_delay_s, LOW, P.minimum_lane_width_m / 0.3048, "yes" if P.one_per_signal else "no"))

R = "/data/media/0/realdata/"
S = sorted((os.path.getmtime(p), p) for p in glob.glob(R + "*--*/rlog.zst"))
S = [p for t, p in S if t > S[-1][0] - 60 * MIN]
W, cs, cc, say, now = 0, None, None, None, None


def clock(t):
  return datetime.datetime.fromtimestamp((t + W) / 1e9).strftime("%H:%M:%S")


def done():
  """What there is to say about one signal"""
  print("%s %s signal on for %.1f s, %.0f - %.0f mph | automatic %s, cruise %s, steering on %d %%" % (
    clock(now["t"]), "LEFT" if now["side"] < 0 else "RIGHT", (now["last"] - now["t"]) / 1e9, now["v"][0], now["v"][1],
    {None: "?", True: "ON", False: "OFF"}[now["auto"]], "on" if now["cruise"] else "off", 100 * now["lat"] / max(now["n"], 1)))
  print("   steps:", ", ".join(now["steps"]) or "none", "| pushed the wheel that way:", "yes" if now["push"] else "no")
  print("   kept waiting by:", ", ".join("%s %.1f s" % (k, v * 0.05) for k, v in now["why"].most_common()) or "nothing",
        "| all good at most %.1f s in a row" % (now["run"] * 0.05))
  if now["wide"]:
    print("   that lane: %.1f ft wide (%.1f - %.1f)" % (median(now["wide"]), min(now["wide"]), max(now["wide"])))
  if now["began"]:
    print("   after it started: moved over %.1f ft, the model took it %d %%" % (now["moved"] / 0.3048, 100 * now["took"]))


def look(m, t, side):
  """One picture of the driving model with the signal on"""
  v = cs.vEgo * 2.237
  now["last"], now["v"] = t, [min(v, now["v"][0]), max(v, now["v"][1])]
  now["n"] += 1
  now["lat"] += bool(cc is not None and cc.latActive)
  now["cruise"] = now["cruise"] or bool(cs.cruiseState.enabled)
  now["push"] = now["push"] or bool(cs.steeringPressed and cs.steeringTorque * side < 0)
  if say is not None:
    now["auto"] = say.auto_configured
  state = str(m.meta.laneChangeState)
  if state != now["state"]:
    now["state"] = state
    now["steps"].append("%s at %.1f s" % (STEPS.get(state, state), (t - now["t"]) / 1e9))
  inner, outer = (1, 0) if side < 0 else (2, 3)
  evidence = adjacent_lane_evidence(m, side, P.minimum_lane_width_m)
  if evidence != LaneEvidence.UNAVAILABLE:
    now["wide"].append(median(side * (b - a) for a, b in zip(m.laneLines[inner].y, m.laneLines[outer].y, strict=True)) / 0.3048)
  if state == "laneChangeStarting":
    now["began"] = True
    now["took"] = max(now["took"], m.meta.desireState[3 if side < 0 else 4])
  if now["began"]:
    step = m.laneLines[inner].y[0] - now["line"]
    now["moved"] -= side * step if abs(step) < 0.3 else 0.0   # more than that: another line is the nearest one now
  else:
    why = ("under %.0f mph" % LOW if v < LOW else "the blind spot" if (cs.leftBlindspot if side < 0 else cs.rightBlindspot) else
           "a turn ahead" if forecast_turn(m, side) else "slowing down" if side < 0 and slowing_signal(cs) else
           "a lane too narrow" if evidence == LaneEvidence.WIDTH_DIP else
           "no clear lane there" if evidence == LaneEvidence.UNAVAILABLE else None)
    now["good"] = 0 if why else now["good"] + 1
    now["run"] = max(now["run"], now["good"])
    if why:
      now["why"][why] += 1
  now["line"] = m.laneLines[inner].y[0]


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
      elif w == "laneChangeAssistWire":
        say = decode(e.laneChangeAssistWire)
      elif w == "modelV2" and cs is not None:
        m, t = e.modelV2, e.logMonoTime
        side = int(cs.rightBlinker) - int(cs.leftBlinker)
        if now and (side != now["side"] or t - now["last"] > 1e9):
          done()
          now = None
        if side:
          if not now:
            v = cs.vEgo * 2.237
            now = {"t": t, "last": t, "side": side, "v": [v, v], "n": 0, "lat": 0, "cruise": False, "push": False, "auto": None, "state": "off",
                   "steps": [], "why": collections.Counter(), "good": 0, "run": 0, "wide": [], "began": False, "took": 0.0, "moved": 0.0, "line": 0.0}
          look(m, t, side)
  except Exception as x:
    print("   (file cut off: %s)" % repr(x)[:60])
if now:
  done()
print("END")
