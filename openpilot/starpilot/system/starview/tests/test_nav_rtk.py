"""Navigation on the RTK receiver's fix (nav_rtk, fork patch 96): off the route on a road beside it, reroutes within
upstream's 2 s, new routes planned from the fix, no reroute loop, lots and garages left to upstream."""
from concurrent.futures import Future
import json
from pathlib import Path
import random

import pytest

from openpilot.starpilot.navigation.owner import NavigationOwner
from openpilot.starpilot.navigation.route_engine import NavigationRoute
from openpilot.starpilot.navigation.runtime import RouteRuntime
from openpilot.starpilot.system.starview import nav_rtk, rtk
from openpilot.starpilot.system.starview.tests.test_rtk import pvt_payload

ROOT = Path(__file__).resolve().parents[5]
S = 1_000_000_000
NORTH = .0004            # the route's road: about 44 m north of the road beside it (latitude 0)


class Executor:
  def __init__(self):
    self.jobs = []

  def submit(self, *args):
    future = Future()
    self.jobs.append((future, args))
    return future


def line(lat, length=.05):
  metres = length * 111_195.
  return NavigationRoute({'distance': metres, 'duration': metres / 15., 'geometry': {'coordinates': [[0., lat], [length, lat]]},
                          'legs': [{'steps': [{'distance': metres, 'duration': metres / 15., 'maneuver': {'type': 'depart'}},
                                              {'distance': 0., 'duration': 0., 'maneuver': {'type': 'arrive'}}]}]})


@pytest.fixture
def drive(tmp_path, monkeypatch):
  """A route along the northern road; drive(seconds, comma, rtk, speed) updates once a second like navigationd."""
  monkeypatch.setattr(NavigationOwner, '_is_metric', lambda self: True)
  owner = NavigationOwner(tmp_path, runtime_source=lambda: None)
  settings = owner.configure({'enabled': True, 'token': 'pk.test'}, '0', True)
  owner.select({'name': 'Far', 'longitude': .06, 'latitude': NORTH}, settings['revision'], True)
  executor = Executor()
  runtime = RouteRuntime(owner, engine=type('Engine', (), {'fetch': None})(), executor=executor)
  fix = [None]
  monkeypatch.setattr(nav_rtk, 'precise_fix', lambda now_ns: fix[0])
  clock = [S]
  runtime.update(clock[0], (clock[0], (0., NORTH), 0., None), 1)
  executor.jobs[0][0].set_result(line(NORTH))

  def run(seconds, comma, rtk_fix, speed, bearing=90.):
    result = None
    for _ in range(seconds):
      clock[0] += S
      fix[0] = None if rtk_fix is None else (*rtk_fix, speed)
      result = runtime.update(clock[0], (clock[0], comma, speed, bearing), 1)
    return result
  run.executor, run.runtime = executor, runtime
  return run


def test_a_road_beside_the_route_reroutes_within_two_seconds(drive):
  drive(3, (.001, NORTH), (.001, NORTH), 12.)                       # on the route: the fix within a metre
  assert drive(2, (.002, .0002), (.002, 0.), 12.)['status'] == 'guiding', 'off for 1 s'
  assert drive(1, (.003, .0002), (.003, 0.), 12.)['status'] == 'routing', 'off for 2 s'
  drive(1, (.004, .0002), (.004, 0.), 12.)
  assert len(drive.executor.jobs) == 2
  assert drive.executor.jobs[1][1][2] == (.004, 0.), 'the new route is planned from the RTK fix, not the comma GPS'


def test_without_a_precise_fix_upstream_keeps_the_route(drive):
  """What happened Dec 14: the comma GPS 22 m from the route line is under upstream's 50 - 75 m."""
  drive(3, (.001, NORTH), None, 12.)
  assert drive(20, (.004, .0002), None, 12.)['status'] == 'guiding'
  assert drive(10, (.006, .0002), None, 3.)['status'] == 'guiding'
  assert len(drive.executor.jobs) == 1


def test_crawling_in_traffic_reroutes_after_two_seconds_not_eight(drive):
  drive(3, (.001, NORTH), (.001, NORTH), 3.)
  assert drive(2, (.002, .0002), (.002, 0.), 3.)['status'] == 'guiding'
  assert drive(1, (.002, .0002), (.002, 0.), 3.)['status'] == 'routing', 'upstream waits 8 s under 5 m/s'


def test_stopped_or_lane_offsets_never_reroute(drive):
  drive(3, (.001, NORTH), (.001, NORTH), 12.)
  assert drive(10, (.002, .0002), (.002, 0.), 1.)['status'] == 'guiding', 'standing in traffic beside the route'
  assert drive(10, (.003, NORTH), (.003, NORTH - .00015), 12.)['status'] == 'guiding', '17 m: a wide road, still on it'
  assert len(drive.executor.jobs) == 1


def test_before_ever_reaching_the_route_only_at_road_speed(drive):
  """Leaving a lot or a garage beside the street: upstream's rule, unless the car is really driving another road."""
  assert drive(10, (.0005, .0002), (.0005, 0.), 3.)['status'] == 'guiding'
  assert drive(3, (.002, .0002), (.002, 0.), 8.)['status'] == 'routing'


def test_a_new_route_still_on_the_other_road_is_left_to_upstream(drive):
  drive(3, (.001, NORTH), (.001, NORTH), 12.)
  drive(4, (.002, .0002), (.002, 0.), 12.)
  assert len(drive.executor.jobs) == 2
  drive.executor.jobs[1][0].set_result(line(NORTH))                 # Mapbox put it on the route's road again
  assert drive(20, (.004, .0002), (.004, 0.), 12.)['status'] == 'guiding'
  assert len(drive.executor.jobs) == 2, 'no reroute loop'


def test_a_new_route_on_the_cars_road_is_checked_again_later(drive):
  drive(3, (.001, NORTH), (.001, NORTH), 12.)
  drive(4, (.002, .0002), (.002, 0.), 12.)
  drive.executor.jobs[1][0].set_result(line(0.))                    # on the car's road this time
  assert drive(5, (.003, 0.), (.003, 0.), 12.)['status'] == 'guiding'
  assert drive(3, (.004, .0002), (.004, NORTH), 12.)['status'] == 'routing', 'missed its turn later: reroutes again'


def test_no_reroute_near_the_destination(drive):
  drive(3, (.04, NORTH), (.04, NORTH), 12.)
  assert drive(10, (.058, .0002), (.058, 0.), 8.)['status'] in ('guiding', 'arrived')
  assert len(drive.executor.jobs) == 1


def test_distance_matches_upstreams_progress():
  random.seed(3)
  points = [[i * .001 + random.uniform(-.0002, .0002), random.uniform(-.0005, .0005)] for i in range(200)]
  route = NavigationRoute({'distance': 22000., 'duration': 1500., 'geometry': {'coordinates': points}, 'legs': [{'steps': [
    {'distance': 22000., 'duration': 1500., 'maneuver': {'type': 'depart'}}, {'distance': 0., 'duration': 0., 'maneuver': {'type': 'arrive'}}]}]})
  state = nav_rtk._State()
  for _ in range(100):
    lon, lat = random.uniform(0, .2), random.uniform(-.002, .002)
    assert nav_rtk.separation(state, route, lon, lat) == pytest.approx(route.progress((lon, lat), 10., None).separation, abs=.05)


def test_only_the_receivers_fresh_precise_fix_counts(tmp_path):
  from openpilot.starpilot.gps.phone import phone_gps
  handoff = tmp_path / 'starpilot_phone_gps.json'
  mono, now = [7_000_000_000], [100.]
  r = rtk.Rtk(port_glob='/nonexistent/*', clock=lambda: now[0], handoff_path=handoff, mono_ns=lambda: mono[0])
  r.handle(0x01, 0x07, pvt_payload(carr=1, hacc_mm=400, lon=-74.006, lat=40.7128))
  fix = nav_rtk.precise_fix(7_300_000_000, handoff)
  assert fix is not None and fix[0] == pytest.approx(-74.006) and fix[1] == pytest.approx(40.7128)
  assert nav_rtk.precise_fix(8_100_000_000, handoff) is None, 'more than a second old'

  def phone(accuracy):
    gps = phone_gps({'latitude': 40.7, 'longitude': -74., 'horizontalAccuracy': accuracy, 'ageMs': 0}, 9_000_000_000)
    handoff.write_text(json.dumps(gps))
  phone(1.)
  assert nav_rtk.precise_fix(9_100_000_000, handoff) is None, "a phone's fix in the same file: not the receiver's"
  mono[0], now[0] = 10_000_000_000, 103.
  r.handle(0x01, 0x07, pvt_payload(hacc_mm=4000))
  assert json.loads(handoff.read_text())['sourceMonoTime'] == 10_000_000_000
  assert nav_rtk.precise_fix(10_100_000_000, handoff) is None, '4 m: not precise'


def test_the_hooks_are_in_place():
  runtime = (ROOT / 'openpilot/starpilot/navigation/runtime.py').read_text()
  assert 'from openpilot.starpilot.system.starview import nav_rtk  # fork' in runtime
  lines = [row.strip() for row in runtime.splitlines()]
  progress = lines.index('progress = self.route.progress(coordinates, speed, bearing)')
  assert lines[progress + 1] == 'progress = nav_rtk.progress(self, progress, now_ns)  # fork'
  hold = lines.index('hold = SLOW_OFF_ROUTE_NS if speed is None or speed < SLOW_MPS else OFF_ROUTE_NS')
  assert lines[hold + 1] == 'hold = nav_rtk.hold(self, hold)  # fork'
  origin = lines.index('coordinates = nav_rtk.origin(coordinates, now_ns)  # fork')
  assert lines[origin + 2].startswith('self.future = self.executor.submit(*self._fetcher(credentials), coordinates,')
  assert 'nav_rtk.mark(gps["sourceMonoTime"], path)' in (ROOT / 'openpilot/starpilot/system/starview/rtk.py').read_text()
  from openpilot.starpilot.navigation import route_engine, runtime as module
  assert (module.OFF_ROUTE_NS, route_engine.SLOW_MPS) == (nav_rtk.OFF_ROUTE_NS, nav_rtk.SLOW_MPS), 'upstream changed them'
