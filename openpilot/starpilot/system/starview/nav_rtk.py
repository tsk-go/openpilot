"""Navigation on the RTK receiver's fix (fork patch 96).

Upstream counts the car off the route only 40 - 100 m from the line (75 m below 5 m/s, then after 8 s), wide enough for
the comma GPS's noise. A road beside the route is closer than that: Dec 14 the route stayed on a service road while the
car drove the parkway next to it, 30 - 50 m away, for 4.6 minutes - no reroute, and the tablet kept asking for the
lane of the route's next turn. On the route the RTK fix stayed within 8 m of the line all drive (the comma's GPS: up
to 29 m, 36 m when it was bad). So with StarView's RTK receiver handing off a precise fix (rtk.py marks each one):
- the car is off the route when that fix is more than OFF_M from the line while moving (MOVING_MPS; before it was ever
  on this route, only from SLOW_MPS: lots and garages), and reroutes after upstream's 2 s at any speed;
- a new route is planned from that fix, not the comma's GPS;
- after a reroute of its own whose new route still starts farther than OFF_M from the car, it leaves that route to
  upstream's rules (no reroute loop).
No precise fix (no receiver, a tunnel, a phone's fix in the same handoff file): upstream's rules alone.
Hooks: navigation/runtime.py (`progress`, `hold`, `origin`), rtk.py (`mark`).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
import math
from pathlib import Path
import weakref

import numpy as np

MARK_NAME = "starview_rtk_handoff.json"   # beside the handoff file (starpilot/gps/phone.handoff_path)
PRECISE_M = 3.0              # the receiver's own accuracy at most (RTK float / fixed: 0.3 - 1.5 m)
MAX_AGE_NS = 1_000_000_000   # the fix at most this old (the receiver hands off 5x a second)
OFF_M = 20.                  # this far from the route line on a precise fix is another road
JOINED_M = 10.               # this close, the car has been on this route
MOVING_MPS = 2.5
SLOW_MPS = 5.                # upstream's (route_engine); never on this route yet: only this fast (not a lot or a garage)
OFF_ROUTE_NS = 2_000_000_000   # upstream's hold at road speed (runtime.OFF_ROUTE_NS), used at any speed


@dataclass
class _State:
  route: object = None
  line: tuple | None = None   # the route's points as arrays (lon, lat)
  joined: bool = False
  active: bool = True         # this module's rule for this route
  rerouted: bool = False      # the last reroute was this module's
  checking: bool = False      # ...so the new route's start is checked against the fix
  off: bool = False           # off the route by the fix on this update


_states: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _state(runtime) -> _State:
  state = _states.get(runtime)
  if state is None:
    state = _states[runtime] = _State()
  return state


def separation(state: _State, route, lon: float, lat: float) -> float:
  """Metres from the fix to the route line (all of it, like upstream's progress), in one pass over arrays."""
  if state.line is None:
    points = np.asarray(route.points, dtype=float)
    state.line = (points[:, 0], points[:, 1])
  lons, lats = state.line
  k = 6371007.2 * math.pi / 180
  x, y = (lons - lon) * k * math.cos(math.radians(lat)), (lats - lat) * k
  if len(x) < 2:
    return float(math.hypot(x[0], y[0])) if len(x) else math.inf
  ax, ay, dx, dy = x[:-1], y[:-1], x[1:] - x[:-1], y[1:] - y[:-1]
  length = dx * dx + dy * dy
  f = np.where(length > 1e-6, np.clip(-(ax * dx + ay * dy) / np.where(length > 1e-6, length, 1.), 0., 1.), 0.)
  return float(np.min(np.hypot(ax + f * dx, ay + f * dy)))


def mark(stamp: int, handoff) -> None:
  """rtk.py, after writing `handoff`: its fix at `stamp` is the receiver's (a phone's fix can't be told apart otherwise)."""
  try:
    path = Path(handoff).with_name(MARK_NAME)
    temporary = path.with_name(MARK_NAME + ".tmp")
    temporary.write_text(json.dumps({"stamp": int(stamp)}))
    temporary.replace(path)
  except OSError:
    pass


def precise_fix(now_ns: int, handoff=None):
  """(lon, lat, speed) of the receiver's fix when it is fresh and precise, else None."""
  from openpilot.starpilot.gps.phone import handoff_path, read_phone_gps
  handoff = Path(handoff) if handoff is not None else handoff_path()
  fix = read_phone_gps(now_ns, path=handoff)
  if fix is None:
    return None
  stamp, gps = fix
  try:
    if not 0 <= now_ns - stamp <= MAX_AGE_NS or not 0 < float(gps.horizontalAccuracy) <= PRECISE_M:
      return None
    with open(handoff.with_name(MARK_NAME)) as f:
      if json.loads(f.read(256)).get("stamp") != stamp:
        return None
    speed = float(gps.speed)
    return float(gps.longitude), float(gps.latitude), speed if math.isfinite(speed) else 0.
  except (OSError, ValueError, TypeError, AttributeError):
    return None


def progress(runtime, value, now_ns: int, fix=None):
  """runtime.update: upstream's Progress, or the same with off_route set when the precise fix is on another road."""
  state = _state(runtime)
  state.off = False
  route = runtime.route
  if route is not state.route:
    state.route, state.line, state.joined, state.active = route, None, False, True
    state.checking, state.rerouted = state.rerouted, False
  fix = precise_fix(now_ns) if fix is None else fix
  if route is None or fix is None:
    state.rerouted = False
    return value
  off_by = separation(state, route, fix[0], fix[1])
  if state.checking:
    state.checking = False
    if off_by > OFF_M:
      state.active = False    # Mapbox started the new route on another road again: rerouting again would only loop
  if off_by <= JOINED_M:
    state.joined = True
  if value.off_route or not state.active or off_by <= OFF_M or fix[2] < (MOVING_MPS if state.joined else SLOW_MPS):
    state.rerouted = False
    return value
  state.off = state.rerouted = True
  runtime.joined_route, runtime.joined = route, True   # upstream's "before joining" rule is for lots: this is a road
  return replace(value, off_route=True, separation=off_by)


def hold(runtime, value: int) -> int:
  """runtime.update: off the route by the precise fix reroutes after upstream's road-speed hold, also when slow."""
  return min(value, OFF_ROUTE_NS) if _state(runtime).off else value


def origin(coordinates, now_ns: int, fix=None):
  """runtime.update: where a new route starts - the precise fix when there is one, else upstream's position."""
  fix = precise_fix(now_ns) if fix is None else fix
  return coordinates if fix is None else fix[:2]
