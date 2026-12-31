"""What went wrong in the last 20 minutes (or as many as given: errors.py 60), in the order it happened: the alerts, the car's CAN going
quiet or invalid, the panda and its faults, openpilot going off and on again, its programs stopping, its error log; and at the end how
often the car's CAN went quiet and openpilot disengaged. Listens to nothing, reads the recordings a piece at a time (a whole minute at
once was too much for the comma while it drives). Saves /data/forddrive/errors.txt. No VIN, no places.
"""
# ruff: noqa: UP031

import sys

sys.path.insert(0, "/data/openpilot")
import os
import re
import glob
import json
import time
import datetime
import collections
import zstandard as z
from openpilot.cereal import log

os.nice(5)
MIN = int(sys.argv[1]) if len(sys.argv) > 1 else 20
O = []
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


def say(*a):
  s = " ".join(str(x) for x in a)
  O.append(s)
  print(s, flush=True)


R = "/data/media/0/realdata/"
S = []
for d in glob.glob(R + "*--*"):
  f = [p for p in (d + "/rlog.zst", d + "/rlog", d + "/qlog.zst") if os.path.exists(p)]
  if f and time.time() - os.path.getmtime(f[0]) < MIN * 60:
    S.append((os.path.getmtime(f[0]), f[0]))
S = [p for _, p in sorted(S)]
say("now", time.strftime("%H:%M:%S"), "|", len(S), "minutes of recording in the last", MIN, "minutes")
W = None
last = {}
seen = collections.Counter()
total = collections.Counter()


def clock(t):
  return datetime.datetime.fromtimestamp((t + W) / 1e9).strftime("%H:%M:%S.%f")[:-5] if W else "%.1f" % (t / 1e9)


QUIET = (False, "[]", "normal", "ok", "(False, 0)", "-")


def ch(k, v, t, text=None):
  v = v if isinstance(v, (bool, int)) else str(v)
  first = k not in last
  if first or not last[k] == v:
    last[k] = v
    if not (first and (v in QUIET or k in ("CAN valid", "harness"))):
      say(" ", clock(t), text if text is not None else "%s: %s" % (k, v))


BORE = {
  "startup",
  "startupMaster",
  "startupNoControl",
  "startupNoCar",
  "pcmEnable",
  "buttonEnable",
  "pcmDisable",
  "buttonCancel",
  "selfdriveInitializing",
  "wrongGear",
  "parkBrake",
  "reverseGear",
  "seatbeltNotLatched",
  "doorOpen",
  "brakeHold",
  "pedalPressed",
  "gasPressedOverride",
  "steerOverride",
  "preEnableStandstill",
  "driverUnresponsive1",
  "wrongCarMode",
}
MS = [0, collections.Counter()]
for p in S:
  n = p.split("/")[-2]
  say("==", n, p.split("/")[-1], os.path.getsize(p) // 1000, "KB, closed", time.strftime("%H:%M:%S", time.localtime(os.path.getmtime(p))))
  lc = None
  bus = collections.Counter()
  tt = [0, 0]
  try:
    for e in events(p):
      try:
        w = e.which()
      except Exception:
        continue
      t = e.logMonoTime
      if w == "initData":
        W = e.initData.wallTimeNanos - t
        if not n.split("--")[:2] == last.get("route"):
          last.clear()
          last["route"] = n.split("--")[:2]
          say(" ", clock(t), "NEW DRIVE, version", e.initData.gitCommit[:7])
      elif w == "clocks":
        W = e.clocks.wallTimeNanos - t
      tt[0] = tt[0] or t
      tt[1] = t
      if w == "can":
        c = 0
        for f in e.can:
          bus[f.src] += 1
          if f.src == 0:
            c += 1
        if c:
          if lc and t - lc > 1.2e8:
            say(" ", clock(lc), "CAR'S CAN QUIET for %.2f s" % ((t - lc) / 1e9))
            total["quiet"] += 1
          lc = t
      elif w == "carState":
        m = e.carState
        ch("CAN valid", m.canValid, t)
        ch("CAN timeout", m.canTimeout, t)
      elif w == "selfdriveState":
        m = e.selfdriveState
        a = (m.alertText1 + " / " + m.alertText2).replace("\n", " ").strip(" /")
        ch("SCREEN", a or "-", t, "SCREEN: " + (a or "-"))
        total["disengaged"] += bool(last.get("engaged") and not m.enabled)
        ch("engaged", m.enabled, t)
      elif w == "onroadEvents":
        v = sorted({str(x.name) for x in e.onroadEvents} - BORE)
        ch("events", v, t)
      elif w == "pandaStates":
        for i, m in enumerate(e.pandaStates):
          if m.uptime < last.get("up", 0):
            say(" ", clock(t), "PANDA RESTARTED, uptime", m.uptime, "s")
          last["up"] = m.uptime
          ch("panda faults", [str(x) for x in m.faults], t)
          ch("key", m.ignitionCan, t, "key on CAN: %s (wire %s)" % (m.ignitionCan, m.ignitionLine))
          ch("safety", str(m.safetyModel), t)
          ch("heartbeat lost", m.heartbeatLost, t)
          ch("safety checks invalid", m.safetyRxChecksInvalid, t)
          ch("harness", str(m.harnessStatus), t)
          for k in ("nmiReset", "hardfaultReset"):
            ch(k, getattr(m, k), t)
          sides = (("the car's side", m.canState0), ("the empty camera side", m.canState2))
          if str(m.harnessStatus) == "flipped":
            sides = (("the car's side", m.canState2), ("the empty camera side", m.canState0))
          for side, c in sides:
            ch("CAN, " + side + ", thrown off", (c.busOff, c.busOffCnt), t)
            x = (c.totalErrorCnt, c.totalRxLostCnt, c.canCoreResetCnt)
            q, last["cnt " + side] = last.get("cnt " + side), x
            if q and (x[0] - q[0] > 20 or x[1:] > q[1:]):
              text = "CAN, %s: +%d errors, +%d lost, +%d restarts, last error %s, counts %d/%d" % (
                (side, *(b - a for a, b in zip(q, x)), c.lastStoredError, c.receiveErrorCnt, c.transmitErrorCnt))
              if side == "the car's side":
                say(" ", clock(t), text)
              elif t - last.get("camera errors", 0) > 2e9:
                say(" ", clock(t), text, "(nothing is plugged in there, normal at a start)")
              if side != "the car's side":
                last["camera errors"] = t
          x = (m.rxBufferOverflow, m.spiErrorCount, m.safetyRxInvalid)
          q, last["cnt"] = last.get("cnt"), x
          if q and any(b > a for a, b in zip(q, x)):
            say(" ", clock(t), "PANDA: +%d overflow, +%d spi errors, +%d bad messages, %.1f V" % (*(b - a for a, b in zip(q, x)), m.voltage / 1000))
          v = round(m.voltage / 1000)
          if v < 11:
            ch("low voltage", v, t)
      elif w == "deviceState":
        m = e.deviceState
        ch("started", m.started, t, "openpilot %s" % ("ONROAD" if m.started else "OFFROAD"))
        ch("thermal", str(m.thermalStatus), t)
        if m.memoryUsagePercent > 88:
          ch("memory full", m.memoryUsagePercent // 3 * 3, t)
      elif w == "managerState":
        for x in e.managerState.processes:
          if x.shouldBeRunning and not x.running:
            ch("proc " + x.name, "NOT RUNNING, exit code %s" % x.exitCode, t)
          elif x.running and "proc " + x.name in last:
            ch("proc " + x.name, "running again", t)
          if x.running:
            k = "pid " + x.name
            if not last.get(k, x.pid) == x.pid:
              say(" ", clock(t), "PROCESS RESTARTED:", x.name)
            last[k] = x.pid
      elif w == "errorLogMessage":
        try:
          j = json.loads(e.errorLogMessage)
          a = str(j.get("msg$s") or j.get("msg") or j)[:170] + (" | " + str(j["exc_info"]).strip().split("\n")[-1][:150] if j.get("exc_info") else "")
        except Exception:
          a = e.errorLogMessage[:200]
        a = re.sub(r"\b[A-HJ-NPR-Z0-9]{17}\b", "(VIN)", a)
        if a.endswith("MISSING"):
          if t - MS[0] > 5e8:
            say(" ", clock(t), "CAR'S MESSAGES MISSING, first", a)
          MS[0] = t
          MS[1][a.split()[0]] += 1
          continue
        seen[a[:60]] += 1
        if seen[a[:60]] < 4:
          say(" ", clock(t), "ERROR LOG:", a)
  except Exception as x:
    say("   file cut off or unreadable:", repr(x)[:100])
  if tt[0]:
    say("   from", clock(tt[0]), "to", clock(tt[1]), "| messages by bus:", {k: v for k, v in sorted(bus.items()) if k < 3 or k in (128, 192)})
say("")
say("IN ALL: the car's CAN quiet", total["quiet"], "times, openpilot disengaged", total["disengaged"], "times")
if MS[1]:
  say("went missing:", dict(MS[1].most_common(20)))
say("comma up since", time.strftime("%H:%M:%S", time.localtime(time.time() - float(open("/proc/uptime").read().split()[0]))))
for p in sorted(glob.glob(R + "crash/*") + glob.glob("/data/community/crashes/*"), key=os.path.getmtime)[-3:]:
  if time.time() - os.path.getmtime(p) < MIN * 60 + 600:
    say(
      "CRASH",
      p,
      time.strftime("%H:%M:%S", time.localtime(os.path.getmtime(p))),
      re.sub(r"\b[A-HJ-NPR-Z0-9]{17}\b", "(VIN)", open(p, errors="replace").read().strip()[-700:]),
    )
os.makedirs("/data/forddrive", exist_ok=True)
open("/data/forddrive/errors.txt", "w").write("\n".join(O))
print("SAVED /data/forddrive/errors.txt")
