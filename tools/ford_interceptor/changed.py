"""When the brakes began to refuse adaptive cruise, and what is different on the car's CAN since. Every start of the last 5 hours (or as many as
given: changed.py 8) in one line, then the newest minutes with the brakes accepting against the first ones of the newest start without:
messages gone or new, bits never seen like that before. Reads the recordings only, takes a minute or two. No VIN, no places.
"""
# ruff: noqa: UP031, TID251

import sys

sys.path.insert(0, "/data/openpilot")
import os
import glob
import time
import datetime
import collections
import zstandard as z
from openpilot.cereal import log

os.nice(5)
HOURS = float(sys.argv[1]) if len(sys.argv) > 1 else 5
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


R = "/data/media/0/realdata/"
VIN = 0x40A  # the car's configuration: its first two bytes only, the rest has the VIN
drives = collections.defaultdict(list)
for d in glob.glob(R + "*--*"):
  name, n = os.path.basename(d).rsplit("--", 1)
  if os.path.exists(d + "/rlog.zst") and time.time() - os.path.getmtime(d + "/rlog.zst") < HOURS * 3600:
    drives[name].append(int(n))


def small(path):
  """From the small recording of a minute: the time, cruise faults, the voltage, the speed"""
  W, fault, volts, fast, first = 0, collections.Counter(), [], 0.0, None
  for e in events(path):
    w = e.which()
    first = first or e.logMonoTime
    if w == "initData":
      W = e.initData.wallTimeNanos - e.logMonoTime
    elif w == "clocks":
      W = e.clocks.wallTimeNanos - e.logMonoTime
    elif w == "carState":
      fault[bool(e.carState.accFaulted)] += 1
      fast = max(fast, e.carState.vEgo)
    elif w == "peripheralState" and e.peripheralState.voltage:
      volts.append(e.peripheralState.voltage / 1000)
  return (first or 0) + W, fault, volts, fast


def big(name, minutes):
  """All of the car's CAN: how often each message came, the bits that were ever 1 and ever 0"""
  N, ones, zeros, first, last = collections.Counter(), {}, {}, None, None
  for n in minutes:
    print("   reading %s minute %d ..." % (name[:8], n), flush=True)
    try:
      for e in events(R + "%s--%d/rlog.zst" % (name, n)):
        if e.which() != "can":
          continue
        first, last = first or e.logMonoTime, e.logMonoTime
        for c in e.can:
          if c.src:
            continue
          a, d = c.address, c.dat[:2] if c.address == VIN else c.dat
          v = int.from_bytes(d, "big") << (64 - 8 * len(d)) if len(d) <= 8 else 0
          N[a] += 1
          ones[a] = ones.get(a, 0) | v
          zeros[a] = zeros.get(a, 0) | (~v & (1 << 64) - 1)
    except Exception as x:
      print("   (file cut off: %s)" % repr(x)[:60])
  return {a: n / max((last - first) / 1e9, 1) for a, n in N.items()}, ones, zeros


good = bad = None
print("starts, the oldest first:")
for name in sorted(drives):
  minutes = sorted(drives[name])
  t = None
  fault, volts, fast = collections.Counter(), [], 0.0
  accepting = []
  for n in minutes:
    p = R + "%s--%d/" % (name, n)
    p += "qlog.zst" if os.path.exists(p + "qlog.zst") else "rlog.zst"
    try:
      a, f, v, s = small(p)
    except Exception as x:
      print("   (file cut off: %s)" % repr(x)[:60])
      continue
    t = t or a
    fault += f
    volts += v
    fast = max(fast, s)
    if f[False] and not f[True]:
      accepting.append(n)
  if t is None:
    continue
  part = 100 * fault[True] / max(sum(fault.values()), 1)
  print("%s %s | %d min | cruise fault %d %% of the time | %.1f - %.1f V | up to %.0f mph" % (
    datetime.datetime.fromtimestamp(t / 1e9).strftime("%H:%M:%S"), name[:8], len(minutes), part, min(volts, default=0), max(volts, default=0), fast * 2.237))
  if accepting and part < 50:
    good = name, accepting[-3:]
  elif part >= 50:
    bad = name, minutes[:3]
if not good or not bad:
  raise SystemExit("END: nothing to compare (needs a start with and one without the fault)")
print("without the fault: %s, with it: %s" % (good[0][:8], bad[0][:8]))
g, b = big(*good), big(*bad)
for a in sorted(set(g[0]) | set(b[0])):
  x, y = g[0].get(a, 0), b[0].get(a, 0)
  if abs(x - y) > max(0.3 * max(x, y), 0.5):
    print("%3x: %.1f a second before, %.1f now" % (a, x, y))
  if a in g[1] and a in b[1]:
    new1, new0 = b[1][a] & ~g[1][a], b[2][a] & ~g[2][a]
    if new1 or new0:
      print("%3x: 1 for the first time %016x, 0 for the first time %016x" % (a, new1, new0))
print("END")
