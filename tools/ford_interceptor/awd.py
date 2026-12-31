"""Is the all-wheel-drive module talking, how full is the 12 V battery, do the brakes accept adaptive cruise? Car on, in Park, 6 s, listens only.
Without the module's two messages (0x261, 0x41C, 20 a second each) the brakes refuse the whole start (their code U011D:87).
"""

import sys
import time

sys.path.insert(0, "/data/openpilot")
import openpilot.cereal.messaging as m

s, p = m.sub_sock("can", timeout=300), m.sub_sock("peripheralState", timeout=100)
awd = car = 0
brakes, volts = None, []
end = time.monotonic() + 6
while time.monotonic() < end:
  got = m.recv_one(s)
  for c in got.can if got else []:
    if c.src == 0:
      car += 1
      awd += c.address in (0x261, 0x41C)
      if c.address == 0x213:
        brakes = "REFUSE" if c.dat[5] >> 2 & 1 else "accept"
  x = m.recv_one_or_none(p)
  if x and x.peripheralState.voltage:
    volts.append(x.peripheralState.voltage / 1000)
print("car:", "on" if brakes else "OFF, start it first")
print("all-wheel-drive module:", f"talks ({awd / 6:.0f} a second)" if awd else "SILENT" if car else "?")
print("brakes:", brakes or "?")
print("battery:", f"{min(volts):.1f} V" if volts else "?")
