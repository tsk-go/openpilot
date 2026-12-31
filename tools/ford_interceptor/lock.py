"""Each condition that keeps openpilot's gas and brake locked (F6), one line each. Car on, in Park, ~8 s, listens only.
Wanted: 1 yes, 2 yes, 3 no, 4 normal, 5 adaptive, 8 open.
"""
# ruff: noqa: UP031

import sys
import time
import collections as C

sys.path.insert(0, "/data/openpilot")
import openpilot.cereal.messaging as m

s = m.sub_sock("can", timeout=300)
q = m.sub_sock("carState", timeout=100)
B = C.defaultdict(C.Counter)
R = {}
e = time.monotonic() + 8
while time.monotonic() < e:
  g = m.recv_one(s)
  for f in g.can if g else []:
    if f.src:
      continue
    a, d = f.address, f.dat
    if a in (0x213, 0x165, 0x430):
      R[a] = d.hex()
    if a == 0x213:
      B["1 brakes ready"]["NO" if d[5] >> 4 & 1 else "yes"] += 1
      B["2 parking brake ready"]["NO" if d[4] & 1 else "yes"] += 1
      B["3 brakes refusing"]["YES" if d[5] >> 2 & 1 else "no"] += 1
    if a == 0x165:
      B["4 engine"][["normal", "waiting", "NOT ALLOWED", "3", "4", "5", "6", "7"][d[0] & 7]] += 1
    if a == 0x430:
      B["5 dashboard"]["adaptive" if d[4] >> 3 & 1 else "REGULAR"] += 1
    if a == 0x3B3:
      B["6 key"][d[0] >> 4] += 1
  x = m.recv_one_or_none(q)
  if x:
    c = x.carState
    B["7 openpilot: cruise"]["on" if c.cruiseState.available else "off"] += 1
    B["8 openpilot: gas and brake"]["LOCKED" if c.cruiseState.nonAdaptive else "open"] += 1
    B["9 openpilot: speed"]["%.1f" % c.vEgoRaw] += 1
for k in sorted(B):
  print(k, "=", ", ".join(str(v) if len(B[k]) == 1 else "%s %d%%" % (v, 100 * n / sum(B[k].values())) for v, n in B[k].most_common(4)))
print("raw", {hex(k): v for k, v in R.items()})
