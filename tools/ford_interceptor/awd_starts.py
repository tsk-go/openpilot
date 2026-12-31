"""Every start of the last 12 hours (or as many as given: awd_starts.py 24): did the all-wheel-drive module talk (0x261, 0x41C), and did the brakes
accept adaptive cruise? Then what else the starts with the brakes refusing have in common and the others don't: messages, and bits that stay as
they are. The first 20 s of each recording only, so it is quick. Listens to nothing. No VIN, no places.
"""
# ruff: noqa: TID251, UP031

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
HOURS = float(sys.argv[1]) if len(sys.argv) > 1 else 12
PIECE = 1 << 20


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


ALL = (1 << 64) - 1
drives = {}
for d in glob.glob("/data/media/0/realdata/*--*"):
  name, n = os.path.basename(d).rsplit("--", 1)
  p = d + "/rlog.zst"
  if os.path.exists(p) and time.time() - os.path.getmtime(p) < HOURS * 3600:
    drives[name] = min(drives.get(name, (int(n), p)), (int(n), p))

table = collections.Counter()
starts = []  # brakes, and of each message the bits always 1 and always 0
for name, (n, p) in sorted(drives.items()):
  W, first, awd, brakes, bits = 0, None, 0, collections.Counter(), {}
  try:
    for e in events(p):
      w = e.which()
      if w == "initData":
        W = e.initData.wallTimeNanos - e.logMonoTime
      elif w == "clocks":
        W = e.clocks.wallTimeNanos - e.logMonoTime
      elif w == "can":
        first = first or e.logMonoTime
        for c in e.can:
          if c.src == 0:
            awd += c.address in (0x261, 0x41C)
            if e.logMonoTime - first > 10e9:
              v = int.from_bytes(c.dat[:8].ljust(8, b"\0"), "big") if c.address != 0x40A else 0  # that one has the VIN
              one, zero = bits.get(c.address, (ALL, ALL))
              bits[c.address] = one & v, zero & ~v
            if c.address == 0x213 and e.logMonoTime - first > 10e9:
              brakes["refuse" if c.dat[5] >> 2 & 1 else "accept"] += 1
        if e.logMonoTime - first > 20e9 and W:
          break
  except Exception as x:
    print("   (file cut off: %s)" % repr(x)[:60])
  if not brakes:
    continue
  says = "talks" if awd > 100 else "SILENT" if not awd else "%d messages" % awd
  does = brakes.most_common(1)[0][0]
  table[says, does] += 1
  starts.append((does, bits))
  print("%s %s%s | all-wheel-drive module %s | brakes %s" % (datetime.datetime.fromtimestamp(((first or 0) + W) / 1e9).strftime("%a %H:%M"), name[:8],
                                                            "" if n == 0 else " (from minute %d)" % n, says, does), flush=True)
print("in all:", ", ".join("%s and %s: %d" % (*k, v) for k, v in table.most_common()) or "nothing to read")
good, bad = [b for d, b in starts if d == "accept"], [b for d, b in starts if d == "refuse"]
if good and bad:
  print("what goes with the brakes refusing (%d starts) and not with accepting (%d):" % (len(bad), len(good)))
  for a in sorted({a for _, b in starts for a in b}):
    x, y = sum(a in b for b in good), sum(a in b for b in bad)
    if abs(x / len(good) - y / len(bad)) > 0.5:
      print("  message %3x: in %d of %d accepting, %d of %d refusing" % (a, x, len(good), y, len(bad)))
      continue
    ones = zeros = 0  # bits that stay 1 (0) in nearly every refusing start and the other way in nearly every accepting one
    for bit in range(64):
      m = 1 << bit
      for i in (0, 1):
        x, y = sum(a in b and bool(b[a][1 - i] & m) for b in good), sum(a in b and bool(b[a][i] & m) for b in bad)
        if y >= 0.8 * len(bad) and x >= 0.8 * len(good):
          ones, zeros = (ones | m, zeros) if i == 0 else (ones, zeros | m)
    if ones or zeros:
      print("  message %3x%s: 1 instead of 0 at %016x, 0 instead of 1 at %016x" % (a, " (the brakes' own)" if a == 0x213 else "", ones, zeros))
print("END")
