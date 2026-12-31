"""What the two blind spot modules say (0x3A6 left, 0x3A7 right), as it changes, and whether openpilot sees it. Car on, 60 s, listens only.
"On" is what openpilot needs; "Disabled" is how the car came. Walk or have a car pass behind each rear corner to see it detect.
"""

import sys
import time

sys.path.insert(0, "/data/openpilot")
import openpilot.cereal.messaging as messaging

STATE = ("off", "off, trailer", "ON", "DISABLED", "invalid", "5", "6", "7")
SEES = ("nothing there", "SOMETHING THERE", "SOMETHING THERE, signal on", "sensor fault", "sensor blocked", "5", "6", "7")
SIDE = {0x3A6: "left ", 0x3A7: "right"}

can, state = messaging.sub_sock("can", timeout=300), messaging.sub_sock("carState", timeout=100)
last, seen, start = {}, set(), time.monotonic()


def say(name, text):
  if last.get(name) != text:
    last[name] = text
    print("%5.1f s  %s: %s" % (time.monotonic() - start, name, text), flush=True)  # noqa: UP031


while time.monotonic() - start < 60:
  event = messaging.recv_one(can)
  for f in event.can if event else []:
    if f.src == 0 and f.address in SIDE:
      seen.add(f.address)
      say(SIDE[f.address] + " module", f"{STATE[f.dat[1] >> 5]}, {SEES[f.dat[2] >> 5]}")
  event = messaging.recv_one_or_none(state)
  if event:
    say("openpilot", f"left {'CAR' if event.carState.leftBlindspot else 'clear'}, right {'CAR' if event.carState.rightBlindspot else 'clear'}")
for address in SIDE.keys() - seen:
  print(SIDE[address], "module: nothing heard")
print("ALL DONE")
