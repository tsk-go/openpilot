"""Driving away from the route's turn (nav_away, fork patch 135), through the real RouteRuntime: no turn for the model,
a new route within upstream's 2 s, no reroute loop, and nothing changes for a car that follows its route."""
from concurrent.futures import Future
import math
from pathlib import Path

import pytest

from openpilot.starpilot.navigation.owner import NavigationOwner
from openpilot.starpilot.navigation.route_engine import NavigationRoute
from openpilot.starpilot.navigation.runtime import RouteRuntime
from openpilot.starpilot.system.starview import nav_away, nav_rtk

ROOT = Path(__file__).resolve().parents[5]
S = 1_000_000_000
M = 1 / 111_195.          # degrees a metre (latitude 0)


class Executor:
  def __init__(self):
    self.jobs = []

  def submit(self, *args):
    future = Future()
    self.jobs.append((future, args))
    return future


def route(points, steps):
  """points in metres (east, north); steps: (length, maneuver at its end, side)"""
  total = sum(row[0] for row in steps)
  rows = [{'distance': 0., 'type': 'depart', 'side': 'none'}]
  legs = []
  before = ('depart', 'none')
  for length, kind, side in steps:
    legs.append({'distance': length, 'duration': length / 8., 'maneuver': {'type': before[0], 'modifier': before[1]}})
    before = (kind, side)
  legs.append({'distance': 0., 'duration': 0., 'maneuver': {'type': before[0], 'modifier': before[1]}})
  del rows
  return NavigationRoute({'distance': total, 'duration': total / 8., 'geometry': {'coordinates': [[x * M, y * M] for x, y in points]},
                          'legs': [{'steps': legs}]})


def corner(last=900.):
  """North for 300 m, left at (0, 0), west to the destination."""
  return route([(0, -300), (0, 0), (-last, 0)], [(300., 'turn', 'left'), (last, 'arrive', 'left')])


@pytest.fixture
def drive(tmp_path, monkeypatch, request):
  last = getattr(request, 'param', 900.)
  monkeypatch.setattr(NavigationOwner, '_is_metric', lambda self: True)
  monkeypatch.setattr(nav_rtk, 'precise_fix', lambda now_ns: None)
  owner = NavigationOwner(tmp_path, runtime_source=lambda: None)
  settings = owner.configure({'enabled': True, 'token': 'pk.test'}, '0', True)
  owner.select({'name': 'Work', 'longitude': -last * M, 'latitude': 0.}, settings['revision'], True)
  executor = Executor()
  runtime = RouteRuntime(owner, engine=type('Engine', (), {'fetch': None})(), executor=executor)
  clock = [S]

  def at(x, y, speed, bearing, seconds=.2):
    clock[0] += int(seconds * S)
    return runtime.update(clock[0], (clock[0], (x * M, y * M), speed, bearing), 1)

  def go(path, speed, bearing):
    return [at(x, y, speed, bearing) for x, y in path]
  at(0, -300, 0., None)
  executor.jobs[0][0].set_result(corner(last))
  at(0, -300, 0., None)
  return type('Drive', (), dict(at=staticmethod(at), go=staticmethod(go), executor=executor, runtime=runtime, clock=clock))


def north(a, b, speed, step=.2):
  n = int((b - a) / (speed * step))
  return [(1., a + i * speed * step) for i in range(n + 1)]


def turned_left(row):
  return row['instruction'].get('maneuverType') == 'turn' and row['controlValid']


@pytest.mark.parametrize('drive', [270.], indirect=True)
def test_the_owners_near_miss(drive):
  """The turn made, turned around, back out the other way: 'turn left' while the corner falls behind. The destination is
  270 m on: so close upstream never reroutes (lots, garages), but the model gets no turn."""
  drive.go(north(-290, -3, 10.), 10., 0.)
  drive.go([(-i * 1.6, 0.) for i in range(60)], 8., 270.)          # onto the last street, 96 m down it
  drive.go([(-96 + i * 1., 0.) for i in range(95)], 5., 90.)       # turned around, back to the corner
  rows = drive.go([(0., -i * .9) for i in range(1, 40)], 4.5, 180.)   # right, away from the corner
  assert all(row['status'] == 'guiding' and row['instruction']['maneuverType'] == 'turn' for row in rows)
  assert not any(turned_left(row) for row in rows), 'no left turn for the model while driving away'
  assert len(drive.executor.jobs) == 1


def test_a_missed_turn_driven_away_from_gets_a_new_route_soon(drive):
  drive.go(north(-290, -3, 10.), 10., 0.)
  rows = drive.go([(0., -3 - i * .9) for i in range(1, 40)], 4.5, 180.)
  assert [turned_left(row) for row in rows].index(False) * .2 <= 1.2
  assert [row['status'] for row in rows].index('routing') * .2 <= 3.6, 'not 20 s'


def test_upstream_alone_kept_the_turn(drive, monkeypatch):
  """What happened Dec 28. When this fails upstream fixed it: drop nav_away."""
  monkeypatch.setattr(nav_away, 'progress', lambda runtime, value, *args: value)
  drive.go(north(-290, -3, 10.), 10., 0.)
  rows = drive.go([(0., -3 - i * .9) for i in range(1, 60)], 4.5, 180.)
  assert all(turned_left(row) for row in rows), 'upstream looks at the direction below 8 m/s now?'


def test_the_way_to_the_turn_is_untouched(drive):
  rows = drive.go(north(-290, -3, 8.), 8., 0.)
  assert all(turned_left(row) for row in rows)
  rows = drive.go([(-i * 1., 0.) for i in range(1, 200)], 5., 270.)
  assert all(row['status'] == 'guiding' and row['instruction']['maneuverType'] == 'arrive' for row in rows)
  assert len(drive.executor.jobs) == 1


def test_a_wide_swing_or_a_noisy_direction_keeps_the_turn(drive):
  """Swinging right before the left turn, the GPS direction jumping about at walking pace, rolling back a little."""
  drive.go(north(-290, -10, 8.), 8., 0.)
  for bearing, y in ((40., -9.), (60., -8.), (200., -7.5), (170., -7.4), (20., -7.), (190., -8.), (180., -9.5), (350., -7.)):
    assert turned_left(drive.at(2., y, 2.2, bearing))
  assert turned_left(drive.at(2., -7., .5, 180.)), 'crawling: the direction says nothing'


def test_across_the_route_is_not_away_from_it(drive):
  """Pulling out of a lot across the road: the nearest point may slide back a little."""
  drive.go(north(-290, -20, 8.), 8., 0.)
  assert all(turned_left(row) for row in drive.go([(1. + i * .6, -20 - i * .5) for i in range(20)], 3., 95.))


def test_standing_at_the_light_changes_nothing(drive):
  drive.go(north(-290, -20, 8.), 8., 0.)
  assert all(turned_left(row) for row in drive.go([(1., -20.)] * 100, 0., 180.))


def test_back_on_the_way_the_turn_is_back(drive):
  drive.go(north(-290, -20, 8.), 8., 0.)
  rows = drive.go([(1., -20 - i * .8) for i in range(1, 9)], 4., 180.)
  assert not turned_left(rows[-1]) and rows[-1]['status'] == 'guiding'
  assert turned_left(drive.go([(1., -26 + i * .8) for i in range(1, 4)], 4., 0.)[-1]), 'turned round again within 2 s'


def test_a_new_route_backwards_again_is_not_asked_for_over_and_over(drive):
  drive.go(north(-290, -20, 8.), 8., 0.)
  drive.go([(1., -20 - i * .8) for i in range(1, 30)], 4., 180.)
  assert len(drive.executor.jobs) == 2
  drive.executor.jobs[1][0].set_result(corner())                   # the map service: turn around, the same corner
  rows = drive.go([(1., -45 - i * .8) for i in range(1, 60)], 4., 180.)
  assert len(drive.executor.jobs) == 2, 'no loop'
  assert rows[-1]['status'] == 'guiding' and rows[-1]['instruction']['maneuverType'] == 'continue', 'and no left turn for the model'
  drive.go(north(-90, -20, 8.), 8., 0.)                            # follows it after all, then drives away again
  drive.go([(1., -20 - i * .8) for i in range(1, 30)], 4., 180.)
  assert len(drive.executor.jobs) == 3


def test_a_road_out_and_back_beside_itself_is_not_driving_away(drive):
  """North, a U-turn, and south again 12 m beside it: the nearest point may be the way back."""
  drive.runtime.route = route([(0, -200), (0, 0), (-12, 0), (-12, -200)], [(200., 'turn', 'uturn'), (12., 'continue', 'left'), (200., 'arrive', 'left')])
  rows = drive.go([(-8., -150 + i * 1.) for i in range(100)], 5., 0.)
  assert all(row['status'] == 'guiding' and row['controlValid'] for row in rows)


def test_the_direction_of_the_line():
  state = nav_away._State()
  line = type('R', (), {'points': corner().points})()
  assert nav_away.against(state, line, (0., -100 * M), 180.) == pytest.approx((180., 180.), abs=.1)
  assert nav_away.against(state, line, (0., -100 * M), 20.) == pytest.approx((20., 20.), abs=.1)
  here, best = nav_away.against(state, line, (0., -10 * M), 270.)
  assert here == pytest.approx(90., abs=.1) and best == pytest.approx(0., abs=.1), 'cutting the corner'
  assert math.isfinite(here)


def test_the_hooks_are_in_place():
  runtime = (ROOT / 'openpilot/starpilot/navigation/runtime.py').read_text()
  lines = [row.strip() for row in runtime.splitlines()]
  assert "from openpilot.starpilot.system.starview import nav_away  # fork: driving away from the route's turn" in lines
  at = lines.index('progress = nav_rtk.progress(self, progress, now_ns)  # fork')
  assert lines[at + 1] == 'progress = nav_away.progress(self, progress, coordinates, speed, bearing)  # fork'
  at = lines.index('hold = nav_rtk.hold(self, hold)  # fork')
  assert lines[at + 1] == 'hold = nav_away.hold(self, hold)  # fork'
