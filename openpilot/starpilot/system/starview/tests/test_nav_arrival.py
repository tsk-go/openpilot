"""A red light before the route's last turn is not arriving (patch 112, nav_routes.stopped_arrival): the owner's Dec 17
drive stopped 15 m before the last turn with the destination 27 m on, and both of upstream's rules (stopped within
100 m of the destination; the route engine's within 40 m of the route's end) took it for arriving - guidance stopped,
the route ended at the light, and the model got no route turn. Through the real RouteRuntime."""
from concurrent.futures import Future
from pathlib import Path

import pytest

from openpilot.starpilot.navigation import runtime as runtime_module
from openpilot.starpilot.navigation.owner import NavigationOwner
from openpilot.starpilot.navigation.route_engine import NavigationRoute
from openpilot.starpilot.navigation.runtime import RouteRuntime
from openpilot.starpilot.system.starview import nav_routes, nav_rtk

OPENPILOT = Path(__file__).resolve().parents[4]
S = 1_000_000_000
DEG = 1 / 111_195.
CORNER = 300 * DEG                    # north 300 m, then left (west) 27 m to the destination
DESTINATION = (-27 * DEG, CORNER)


class Executor:
  def __init__(self):
    self.jobs = []

  def submit(self, *args):
    future = Future()
    self.jobs.append((future, args))
    return future


def last_turn_route(turn=True):
  if not turn:
    coordinates = [[0., 0.], [0., CORNER + 27 * DEG]]
    steps = [{'distance': 327., 'duration': 40., 'maneuver': {'type': 'depart'},
              'bannerInstructions': [{'primary': {'text': 'Destination', 'type': 'arrive'}}]},
             {'distance': 0., 'duration': 0., 'maneuver': {'type': 'arrive'}}]
    return NavigationRoute({'distance': 327., 'duration': 40., 'geometry': {'coordinates': coordinates}, 'legs': [{'steps': steps}]})
  steps = [{'distance': 300., 'duration': 36., 'maneuver': {'type': 'depart'},
            'bannerInstructions': [{'primary': {'text': 'Next Street', 'type': 'turn', 'modifier': 'left'}}]},
           {'distance': 27., 'duration': 4., 'maneuver': {'type': 'turn', 'modifier': 'left'},
            'bannerInstructions': [{'primary': {'text': 'Destination', 'type': 'arrive'}}]},
           {'distance': 0., 'duration': 0., 'maneuver': {'type': 'arrive'}}]
  return NavigationRoute({'distance': 327., 'duration': 40., 'legs': [{'steps': steps}],
                          'geometry': {'coordinates': [[0., 0.], [0., CORNER], list(DESTINATION)]}})


@pytest.fixture
def drive(tmp_path, monkeypatch):
  def make(turn=True, ours=True):
    monkeypatch.setattr(NavigationOwner, '_is_metric', lambda self: True)
    monkeypatch.setattr(nav_rtk, 'precise_fix', lambda now_ns: None)
    if not ours:
      monkeypatch.setattr(runtime_module, 'stopped_arrival', lambda progress, arriving: arriving)
    owner = NavigationOwner(tmp_path / ('turn' if turn else 'straight') / ('ours' if ours else 'upstream'),
                            runtime_source=lambda: None)
    settings = owner.configure({'enabled': True, 'token': 'pk.test'}, '0', True)
    destination = DESTINATION if turn else (0., CORNER + 27 * DEG)
    owner.select({'name': 'Destination', 'longitude': destination[0], 'latitude': destination[1]},
                 settings['revision'], True)
    executor = Executor()
    runtime = RouteRuntime(owner, engine=type('Engine', (), {'fetch': None})(), executor=executor)
    clock = [S]
    runtime.update(clock[0], (clock[0], (0., 0.), 0., None), 1)
    executor.jobs[0][0].set_result(last_turn_route(turn))

    def run(seconds, position, speed, bearing=0.):
      result = None
      for _ in range(seconds):
        clock[0] += S
        result = runtime.update(clock[0], (clock[0], position, speed, bearing), 1)
      return result
    return run
  return make


def test_a_red_light_before_the_last_turn_is_not_arriving(drive):
  run = drive()
  assert run(3, (0., 200 * DEG), 8.)['status'] == 'guiding'
  for _ in range(4):                                                 # 20 s at the light, 8 m before the turn
    result = run(5, (0., CORNER - 8 * DEG), 0.)
    assert result['status'] == 'guiding' and result['controlValid'], 'the route turn stays given'
    assert result['instruction']['maneuverModifier'] == 'left'
  result = run(8, DESTINATION, 0., 270.)                             # turned, parked at the destination
  assert result['status'] == 'arrived'


def test_upstream_alone_ended_the_route_at_the_light(drive):
  run = drive(ours=False)
  run(3, (0., 200 * DEG), 8.)
  result = run(1, (0., CORNER - 8 * DEG), 0.)
  assert not result['controlValid'], 'guidance stopped at once: no route turn for the model'
  assert run(5, (0., CORNER - 8 * DEG), 0.)['status'] == 'arrived'


def test_no_turn_ahead_is_upstreams_arrival(drive):
  run = drive(turn=False)
  run(3, (0., 200 * DEG), 8.)
  assert run(6, (0., CORNER - 8 * DEG), 0.)['status'] == 'arrived', 'stopped near it on the way straight in'


def test_stopped_arrival_rule():
  def progress(kind, modifier, distance, remaining):
    return type('P', (), {'instruction': {'maneuverType': kind, 'maneuverModifier': modifier, 'distanceMeters': distance,
                                          'remainingDistanceMeters': remaining}})()
  assert nav_routes.stopped_arrival(progress('turn', 'left', 15., 27.), True) is False
  assert nav_routes.stopped_arrival(progress('turn', 'sharpRight', 5., 40.), True) is False
  assert nav_routes.stopped_arrival(progress('arrive', '', 27., 27.), True) is True
  assert nav_routes.stopped_arrival(progress('turn', 'straight', 15., 27.), True) is True
  assert nav_routes.stopped_arrival(progress('turn', 'left', 27., 27.), True) is True    # the turn is the end itself
  assert nav_routes.stopped_arrival(progress('turn', 'left', 15., 27.), False) is False
  assert nav_routes.stopped_arrival(object(), True) is True                             # never breaks upstream's rule


def test_the_hook_is_in_place():
  runtime = (OPENPILOT / "starpilot/navigation/runtime.py").read_text()
  assert "from openpilot.starpilot.system.starview.nav_routes import stopped_arrival  # fork" in runtime
  upstream = ("    arriving = progress.arrived or (speed is not None and speed < 2 and\n" +
              "                                    distance(coordinates, (selected['longitude'], selected['latitude']))" +
              " < STOPPED_RADIUS_M)\n")
  assert upstream + "    arriving = stopped_arrival(progress, arriving)  # fork" in runtime
