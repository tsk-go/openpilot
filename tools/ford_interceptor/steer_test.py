"""An empty lot test: does anything in Ford's steering message turn the wheel faster than what openpilot sends now? Car on, openpilot
running and steering, about 10 mph, hands off but close. About 8 minutes. SENDS nothing itself: it tells openpilot what to ask for
(starview_steer_test.py, patch F15), inside the comma's own limits. Stops by itself when the wheel is touched or outside 5 - 13 mph;
Ctrl+C ends it. Saves /data/forddrive/steer_test.json.
"""
# ruff: noqa: UP031

import json
import os
import signal
import sys
import time

sys.path.insert(0, "/data/openpilot")

OUT = "/data/forddrive/steer_test.json"
STEP = 2.5  # s of asking
REST = 3.5  # s of straight ahead before the next: the power steering's own target has to come back
SPEEDS = 7., 13.  # mph
MPH = .44704
TRIES = 3


class Car:
  """What is heard, newest last: (time, speed m/s, wheel deg, + = left, hand on it, openpilot steering)."""

  def __init__(self):
    self.rows, self.lat, self.sent, self.power_steering = [], False, [], []

  def add(self, now, speed, wheel, pressed):
    self.rows.append((now, speed, wheel, pressed, self.lat))

  def last(self, seconds):
    end = self.rows[-1][0] - seconds if self.rows else 0.
    index = len(self.rows)
    while index and self.rows[index - 1][0] >= end:
      index -= 1
    return self.rows[index:]


def why_not(car, rested):
  """Why the next step can't start yet; None: it can."""
  rows = car.last(1.)
  if len(rows) < 50:
    return "waiting for openpilot"
  _, speed, wheel, _, lat = rows[-1]
  if not lat:
    return "openpilot isn't steering: press the cruise button, foot off the brake"
  if speed < SPEEDS[0] * MPH:
    return "drive about 10 mph"
  if speed > SPEEDS[1] * MPH:
    return "slower: about 10 mph"
  if any(row[3] for row in rows):
    return "hands off the wheel, but close"
  if abs(wheel) > 8. or max(row[2] for row in rows) - min(row[2] for row in rows) > 3.:
    return "get it straight, then let go"
  return None if rested >= REST else "straight on"


def measure(rows, side):
  """Of one step: how fast the wheel turned to that side (deg/s, over its best second), its best half second, how far it got."""
  start, zero = rows[0][0], rows[0][2]
  turned = [(row[0] - start, -(row[2] - zero) * side) for row in rows]
  at = lambda t: min(turned, key=lambda x: abs(x[0] - t))[1]  # noqa: E731
  best = lambda s: max(at(t / 10. + s) - at(t / 10.) for t in range(round((STEP - s) * 10) + 1)) / s  # noqa: E731
  return round(best(1.), 1), round(best(.5), 1), round(at(STEP), 1)


def second_round(results, cases):
  """The quicker ones again, and what openpilot does now beside them."""
  now = average(results, "now")
  better = sorted((c for c in cases if c != "now" and average(results, c) > max(1.3 * now, now + 3.)), key=lambda c: -average(results, c))
  return ["now", *better[:2]]


def average(results, name):
  speeds = [r["speed"] for r in results if r["case"] == name]
  return sum(speeds) / len(speeds) if speeds else 0.


def run(car, tick, order, say, cases, results):
  """tick(): the next carState into car, the time. order(number, case, side): to openpilot. The results go into results."""
  number, rested_from, told, told_at = 0, tick(), None, 0.
  todo = [(c, s, 0) for c in cases for s in (-1, 1)]
  first = True
  while todo:
    name, side, tries = todo.pop(0)
    number += 1
    while True:  # wait for the car to go straight on
      now = tick()
      order(number, "rest", 0)
      reason = why_not(car, now - rested_from)
      if reason is None:
        break
      if reason != told:
        told, told_at = reason, now
      elif now - told_at > 3. and reason != "straight on":
        say("   " + reason)
        told_at = now + 7.
    number, begun, told = number + 1, now, None
    count = len(car.rows) - 1
    while now - begun < STEP + .05:
      now = tick()
      order(number, name, side)
      _, speed, wheel, pressed, lat = car.rows[-1]
      if pressed or not lat or not 4.5 * MPH < speed < 13.9 * MPH or abs(wheel) > 75.:
        break
    rows, rested_from = car.rows[count:], now
    whole = now - begun >= STEP or abs(rows[-1][2]) > 75.
    if whole:
      speed, fastest, turned = measure(rows, side)
      results.append({"case": name, "side": side, "speed": speed, "fastest": fastest, "turned": turned, "mph": round(rows[-1][1] / MPH, 1),
                      "rows": [[round(r[0] - begun, 3), round(r[1], 2), round(r[2], 1)] for r in rows]})
      say("%2d left | %-38s %s: %5.1f deg a second, %4.0f deg in all" % (len(todo), cases[name], "right" if side > 0 else "left ", speed, turned))
    else:
      say("%2d left | %-38s %s: broken off, comes again" % (len(todo) + 1, cases[name], "right" if side > 0 else "left "))
      if tries + 1 < TRIES:
        todo.append((name, side, tries + 1))
    if not todo and first:
      first = False
      todo = [(c, s, 1) for c in second_round(results, list(cases)) for s in (-1, 1)]
      say("Second round: the quicker ones once more")


def verdict(results, cases):
  now = average(results, "now")
  lines = ["", "How fast the wheel turned (deg a second, average of left and right):"]
  for name in sorted(cases, key=lambda c: -average(results, c)):
    count = sum(r["case"] == name for r in results)
    lines.append("  %-38s %5.1f  (%d)" % (cases[name], average(results, name), count) if count else "  %-38s not measured" % cases[name])
  best = max((c for c in cases if c != "now"), key=lambda c: average(results, c))
  if not now:
    lines.append("RESULT: not enough measured")
  elif average(results, best) > max(1.3 * now, now + 3.):
    lines.append(f"RESULT: \"{cases[best]}\" is faster: {average(results, best):.0f} instead of {now:.0f}")
  else:
    lines.append(f"RESULT: nothing is clearly faster than the {now:.0f} deg a second we have")
  return lines


def main():
  import openpilot.cereal.messaging as messaging
  from openpilot.common.params import Params
  from opendbc.car.ford.starview_steer_test import CASES, ORDER

  params, cases = Params(), {name: case.text for name, case in CASES.items()}
  if str(params.get("FordPrefLateralControl")) != "2":
    raise SystemExit("Set Ford Controller to BluePilot Curvature first.")
  pause = params.get("PauseLateralSpeed")
  car, sm, can = Car(), messaging.SubMaster(["carState", "carControl"], poll="carState"), messaging.sub_sock("can")

  def tick():
    while True:
      sm.update(1000)
      if sm.updated["carControl"]:
        car.lat = sm["carControl"].latActive
      for event in messaging.drain_sock(can):
        for f in event.can:
          if f.src == 128 and f.address == 0x3D3:
            car.sent.append([round(time.monotonic(), 3), bytes(f.dat).hex()])
          elif f.src == 0 and f.address == 0x3CC and (not car.power_steering or car.power_steering[-1][1] != bytes(f.dat).hex()):
            car.power_steering.append([round(time.monotonic(), 3), bytes(f.dat).hex()])
      if sm.updated["carState"]:
        cs, now = sm["carState"], time.monotonic()
        car.add(now, cs.vEgo, cs.steeringAngleDeg, cs.steeringPressed)
        return now

  def order(number, name, side):
    with open(ORDER + ".new", "w") as f:
      f.write(f"{time.monotonic_ns()} {number} {name} {side}")
    os.replace(ORDER + ".new", ORDER)

  def stop(*_):
    raise KeyboardInterrupt

  signal.signal(signal.SIGHUP, stop)  # the terminal is gone: everything is put back all the same
  signal.signal(signal.SIGTERM, stop)
  results, say = [], lambda text: print(text, flush=True)
  say("STEERING TEST. Empty lot only, nobody around. Drive straight at about 10 mph and let go of the wheel, hands close to it.")
  say("The wheel turns by itself for 2.5 s, left and right in turn. Take it any time. Turn around whenever you need to: it waits.\n")
  try:
    if pause:
      params.put("PauseLateralSpeed", 0.)
    run(car, tick, order, say, cases, results)
  except KeyboardInterrupt:
    pass
  finally:
    for name in (ORDER, ORDER + ".new"):
      if os.path.exists(name):
        os.remove(name)
    if pause:
      params.put("PauseLateralSpeed", pause, block=True)
    if results:
      os.makedirs(os.path.dirname(OUT), exist_ok=True)
      with open(OUT, "w") as f:
        json.dump({"results": results, "sent": car.sent, "power_steering": car.power_steering}, f)
  say("\n".join(verdict(results, cases)) + f"\nSAVED {OUT}" if results else "\nStopped, nothing measured.")
  if pause:
    say(f"\"Pause steering below\" is back to {pause:g}.")


if __name__ == "__main__":
  main()
