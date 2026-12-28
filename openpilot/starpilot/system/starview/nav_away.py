"""Driving away from the route's turn (fork patch 135).

Upstream finds where the car is on the route by the nearest point of the line alone, and looks at the car's direction
only from 8 m/s. Dec 28: the owner had made the route's last left turn, turned around and come back out the other way.
The nearest point was the corner again, so the route said "turn left in 3 m", then 6, 13, 30 ... 100 m as he drove away
from it. The tablet signalled left, the model got the route's left turn and at 13 mph the van turned left where there is
no street ("almost drove me into a car"). It took 20 s until upstream rerouted.

Now: the way left along the route grows by BACK_M while the car moves the other way (AWAY_DEG or more off, and no part
of the route within NEAR_M runs the car's way) = driving away. The route is off then: no turn for the model, no slowing
for it, and a new route after upstream's 2 s at any speed (never within 300 m of the destination: upstream's rule). If
that new route points backwards again before the car ever followed it (a dead end), it isn't asked again and again: its
turn is only kept from the model ("continue").
Ends when the car goes the route's way again. Standing or crawling (under MOVING_MPS) changes nothing.
Hooks: navigation/runtime.py (`progress` and `hold`, right after nav_rtk's).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
import weakref

import numpy as np

MOVING_MPS = 2.0
BACK_M = 4.0        # the way left has grown this much
JUMP_M = 30.0       # more than this at once: the nearest point moved to another part of the route, not the car
AWAY_DEG = 110.
ALIGNED_DEG = 75.   # upstream's (route_engine)
NEAR_M = 25.
FOLLOWED_M = 30.    # a new route counts as followed after this much along it, the right way
OFF_ROUTE_NS = 2_000_000_000


@dataclass
class _State:
  route: object = None
  line: tuple | None = None
  low: float = math.inf      # the least way left so far
  last: float = math.nan
  high: float = -math.inf    # the most
  away: bool = False
  asked: bool = False        # this module's reroute is what made the next route
  quiet: bool = False        # so this route isn't rerouted again before it was followed


_states: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _state(runtime) -> _State:
  state = _states.get(runtime)
  if state is None:
    state = _states[runtime] = _State()
  return state


def _off(a, b):
  return np.abs((a - b + 180.) % 360. - 180.)


def against(state: _State, route, position, bearing: float) -> tuple[float, float]:
  """How far (degrees) the car's direction is off the route's at its nearest point, and at best within NEAR_M."""
  if state.line is None:
    points = np.asarray(route.points, dtype=float)
    state.line = (points[:, 0], points[:, 1])
  lon, lat = float(position[0]), float(position[1])
  k = 6371007.2 * math.pi / 180
  x, y = (state.line[0] - lon) * k * math.cos(math.radians(lat)), (state.line[1] - lat) * k
  dx, dy = np.diff(x), np.diff(y)
  length = dx * dx + dy * dy
  real = length > 1e-4
  if not real.any():
    return 0., 0.
  ax, ay, dx, dy, length = x[:-1][real], y[:-1][real], dx[real], dy[real], length[real]
  f = np.clip(-(ax * dx + ay * dy) / length, 0., 1.)
  away = np.hypot(ax + f * dx, ay + f * dy)
  off = _off(np.degrees(np.arctan2(dx, dy)), bearing)
  near = away <= max(NEAR_M, float(away.min()) + .1)
  return float(off[int(np.argmin(away))]), float(off[near].min())


def progress(runtime, value, position, speed, bearing):
  """runtime.update: upstream's Progress, or the same with the route off (or its turn left out) while driving away."""
  state, route = _state(runtime), runtime.route
  if route is not state.route:
    asked = state.asked
    state.__init__(route=route, quiet=asked)
  if route is None:
    return value
  left = float(value.instruction['remainingDistanceMeters'])
  state.high = max(state.high, left)
  if state.high - left >= FOLLOWED_M:
    state.quiet = False
  if not math.isnan(state.last) and abs(left - state.last) > JUMP_M:
    state.low, state.away = left, False
  state.last = left
  state.low = min(state.low, left)
  if speed is not None and bearing is not None and math.isfinite(speed) and math.isfinite(bearing) and speed >= MOVING_MPS:
    here, best = against(state, route, position, bearing)
    if best < ALIGNED_DEG:
      state.away, state.low = False, left
    elif here >= AWAY_DEG and left - state.low >= BACK_M:
      state.away = True
  if not state.away:
    state.asked = False
    return value
  if state.quiet:
    return replace(value, instruction={**value.instruction, 'maneuverType': 'continue', 'maneuverModifier': 'none'})
  state.asked = True
  return replace(value, off_route=True)


def hold(runtime, value: int) -> int:
  """runtime.update: driving away reroutes after upstream's road-speed hold, also when slow."""
  state = _state(runtime)
  return min(value, OFF_ROUTE_NS) if state.away and not state.quiet else value
