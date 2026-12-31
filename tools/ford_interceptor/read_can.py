"""For a computer: what a signal does in the .can files of pack_drive.py / pack_steer.py.

  python3 tools/ford_interceptor/read_can.py 00000002--3.can DesiredTorqBrk AccBrkDeny_B_Actl AccBrkDis_B_Actl

Prints every change. A file is records of <QHBB (time in us, address, bus, length) and the bytes. Bus 0 the car, 2 the camera's
side, 64 what openpilot asked the panda to send, 128 what the panda sent, 192 what it refused.
"""

import re
import struct
import sys
from pathlib import Path

DBC = Path(__file__).resolve().parents[2] / "opendbc_repo/opendbc/dbc/ford_lincoln_base_pt.dbc"


def frames(path):
  data, o = Path(path).read_bytes(), 0
  while o + 12 <= len(data):
    t, addr, bus, n = struct.unpack_from("<QHBB", data, o)
    yield t / 1e6, addr, bus, data[o + 12 : o + 12 + n]
    o += 12 + n


def signals(message):
  """The message's address, its signals and the names of their values."""
  text = DBC.read_text()
  head = re.search(rf"^BO_ (\d+) {message}: .*\n((?: SG_ .*\n)*)", text, re.M)
  if head is None:
    raise SystemExit(f"no message {message} in {DBC.name}")
  sigs = {
    m[1]: (int(m[2]), int(m[3]), m[4] == "1", m[5] == "-", float(m[6]), float(m[7]))
    for m in re.finditer(r"^ SG_ (\S+)[^:]*: (\d+)\|(\d+)@(\d)([+-]) \(([^,]+),([^)]+)\)", head[2], re.M)
  }
  names = {m[1]: {int(a): b for a, b in re.findall(r'(\d+) "([^"]*)"', m[2])} for m in re.finditer(rf"^VAL_ {head[1]} (\S+) (.*);", text, re.M)}
  return int(head[1]), sigs, names


def value(data, sig):
  start, size, little, signed, factor, offset = sig
  if little:
    v = int.from_bytes(data, "little") >> start & (1 << size) - 1
  else:
    first = start // 8 * 8 + 7 - start % 8
    v = int.from_bytes(data, "big") >> len(data) * 8 - first - size & (1 << size) - 1
  if signed and v >> size - 1:
    v -= 1 << size
  return v * factor + offset


def main(path, message, *wanted):
  addr, sigs, names = signals(message)
  wanted, last = wanted or tuple(sigs), {}
  for t, a, bus, data in frames(path):
    if a != addr:
      continue
    now = {name: value(data, sigs[name]) for name in wanted}
    if now != last.get(bus):
      last[bus] = now
      print(f"{t:12.3f}  bus {bus:3d}  " + "  ".join(f"{k} = {v:g} {names.get(k, {}).get(int(v), '')}".rstrip() for k, v in now.items()))


if __name__ == "__main__":
  if len(sys.argv) < 3:
    raise SystemExit(__doc__)
  main(*sys.argv[1:])
