"""The car ahead that turned first (turned_car.py): a made-up corner, a car that turns ahead of the van and stops in it."""
import inspect
import math
from types import SimpleNamespace as NS

import numpy as np
import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from openpilot.starpilot.system.starview import turned_car as tc

DT = 0.05
CORNER, RADIUS = 20.0, 9.0      # m straight, then a 90-degree corner
T0 = 5_000_000_000


def _cp(fingerprint=CAR.TOYOTA_SIENNA_4TH_GEN):
  cp = interfaces[fingerprint].get_non_essential_params(fingerprint)
  cp.openpilotLongitudinalControl = True
  return cp


def way(s, side=-1):
  """(x, y, heading) this far along: straight, a corner to the right (side -1) or left (1), straight again."""
  if s <= CORNER:
    return s, 0.0, 0.0
  a = min((s - CORNER) / RADIUS, math.pi / 2)
  on = max(s - CORNER - RADIUS * math.pi / 2, 0.0)
  return CORNER + RADIUS * math.sin(a), side * (RADIUS * (1 - math.cos(a)) + on), side * a


def straight(s, side=-1):
  return s, 0.0, 0.0


class World:
  """The van and one car on the same way; the radar sees 18 degrees to each side, the camera says it drives as fast as we do."""
  def __init__(self, gap=18.0, v=3.8, lead_v=3.0, stops_at=None, side=-1, road=way, camera=lambda t: 0.9, module=None, start=0.0, **kw):
    self.s, self.v, self.lead_s, self.lead_v, self.stops_at = start, v, start + gap, lead_v, stops_at
    self.side, self.road, self.camera = side, road, camera
    self.t = 0.0
    self.blinker = ""
    self.events = []
    self.module = module or tc.TurnedCar(kw.pop("cp", _cp()), lambda name, **k: self.events.append((name, k)), off_path=kw.pop("off_path", "/nonexistent"))
    self.extra, self.two, self.radar_sees, self.rate_error, self.aside = [], None, None, 1.05, 0.0

  def pose(self):
    return self.road(self.s, self.side)

  def from_van(self, x, y):
    px, py, h = self.pose()
    dx, dy = x - px, y - py
    return dx * math.cos(h) + dy * math.sin(h), dy * math.cos(h) - dx * math.sin(h)

  def step(self):
    if self.stops_at is not None and self.lead_s >= self.stops_at:
      self.lead_v = max(self.lead_v - 2.5 * DT, 0.0)
    h0 = self.pose()[2]
    self.s += self.v * DT
    self.lead_s += self.lead_v * DT
    self.t += DT
    rate = (self.pose()[2] - h0) / DT
    lx, ly, lh = self.road(self.lead_s, self.side)
    ahead, left = self.from_van(lx, ly - self.side * self.aside)
    d = ahead - tc.RADAR_TO_CAMERA
    speed = self.lead_v * math.cos(lh - self.pose()[2])
    seen = d > 0.75 and abs(math.atan2(left, d)) < math.radians(18) if self.radar_sees is None else self.radar_sees
    tracks = {7: NS(identifier=7, dRel=d, yRel=left, vRel=speed - self.v, vLead=speed)} if seen else {}
    tracks |= {t.identifier: t for t in self.extra}
    p = self.camera(self.t)
    absent = NS(present=False, radar=False, dRel=0., yRel=0., vLead=0., radarTrackId=-1)
    if seen:
      one = NS(present=True, radar=True, dRel=d, yRel=left, vLead=speed, radarTrackId=7)
    elif p > 0.5:
      one = NS(present=True, radar=False, dRel=d, yRel=left, vLead=self.v, radarTrackId=-1)
    else:
      one = absent
    path = np.array([self.from_van(*self.road(self.s + k, self.side)[:2]) for k in np.linspace(0, 25, 33)])
    self.model = NS(position=NS(x=path[:, 0].tolist(), y=(-path[:, 1]).tolist()), orientationRate=NS(z=[-rate * self.rate_error] * 33),
                    leadsV3=[NS(prob=p, x=[ahead], y=[-left], v=[self.v], xStd=[2.0], yStd=[1.2])])
    self.radard = NS(v_ego=self.v, radar_state_valid=True, tracks=tracks, radar_state=NS(leadOne=one, leadTwo=self.two or absent))
    self.sm = {"modelV2": self.model, "carState": NS(leftBlinker=self.blinker == "left", rightBlinker=self.blinker == "right")}
    self.sm = type("SM", (dict,), {})(self.sm)
    self.sm.logMonoTime = {"modelV2": T0 + int(round(self.t * 1e9))}
    self.module.update(self.radard, self.sm)
    self.gap = self.lead_s - self.s - tc.RADAR_TO_CAMERA
    return self.module.lead

  def run(self, seconds, until=0.5):
    out = []
    for _ in range(int(round(seconds / DT))):
      if self.lead_s - self.s - tc.RADAR_TO_CAMERA < until:
        break
      out.append((self.t, self.step(), self.gap, self.v))
    return out


def dark(t0, t1, p=0.9):
  return lambda t: 0.1 if t0 <= t <= t1 else p


def brake(v, lead):
  return max(v - lead["vLead"], 0.0) ** 2 / (2 * max(lead["dRel"] - 4.0, 0.5))


@pytest.mark.parametrize("side", (-1, 1))
def test_a_car_that_stopped_in_the_corner_is_still_there(side):
  w = World(stops_at=30.0, side=side, camera=dark(4.2, 5.4))
  out = w.run(8, until=2.0)
  lost = next(i for i, o in enumerate(out) if o[1])
  assert out[lost][2] > 9                                       # from the moment the radar lost it
  after = out[lost:]
  assert all(o[1] for o in after)                               # and to the end, seen or not
  assert all(abs(o[1]["dRel"] - o[2]) < 2.5 for o in after)
  late = [o for o in after if o[0] > 6.0]
  assert late and all(o[1]["vLead"] < 1.0 for o in late)        # standing, whatever the camera says of its speed
  assert w.radard.radar_state.leadOne.vLead == w.v              # upstream's own lead is untouched
  assert w.radard.radar_state.leadTwo is w.module.lead and w.module.lead["radar"] is False
  assert [e[1]["what"] for e in w.events] == ["start"] and w.events[0][0] == "starview.turned_car"


def test_nothing_while_the_radar_sees_it_or_on_a_straight_road():
  assert not any(o[1] for o in World(stops_at=30.0, road=straight, camera=dark(2.0, 9.0)).run(6))
  w = World(stops_at=30.0)
  w.radar_sees = True
  assert not any(o[1] for o in w.run(6))
  w = World(stops_at=30.0, road=straight)                       # and lost by the radar on a straight road
  w.run(2)
  w.radar_sees = False
  assert not any(o[1] for o in w.run(4))


def test_a_car_that_never_drove_ahead_of_us_is_left_to_upstream():
  assert not any(o[1] for o in World(gap=26.0, lead_v=0.0, camera=dark(3.0, 4.0)).run(6))
  w = World(stops_at=30.0, camera=dark(4.2, 5.4))
  w.module.followed = 0.0
  w.radar_sees = False                                          # only the camera ever saw it
  assert not any(o[1] for o in w.run(8))


def test_a_guess_only_eases_off_and_ends():
  w = World(v=4.0, lead_v=4.5, camera=lambda t: 0.1)            # it turned and drove on
  out = w.run(12)
  acting = [o for o in out if o[1]]
  assert acting and acting[-1][0] - acting[0][0] < tc.KEEP_S + 0.4
  assert all(brake(o[3], o[1]) <= tc.GUESS_BRAKE + 1e-6 for o in acting)
  assert not out[-1][1]
  w = World(stops_at=30.0, camera=dark(3.0, 99.0))       # it stopped, and nothing ever sees it again
  out = [o for o in w.run(12) if o[1]]
  assert out and max(brake(o[3], o[1]) for o in out) <= tc.GUESS_BRAKE + 1e-6
  assert min(o[1]["dRel"] for o in out) >= tc.GUESS_NEAR_M - 0.3


def test_dropped_when_it_should_be_in_plain_view():
  w = World(stops_at=30.0, camera=dark(4.2, 99.0))
  w.run(4.6)
  assert w.module.lead
  w.v = 0.6                                                     # the van all but waits, the corner opens up in front of it
  w.road = straight
  w.module._headings = []
  w.radar_sees = False
  for _ in range(int((tc.CLEAR_S + 0.2) / DT)):
    w.step()
  assert w.module.state is None


def test_a_car_the_radar_sees_driving_somewhere_else_is_forgotten():
  w = World()
  w.run(2.0)
  assert w.module.followed > 1.0
  w.radar_sees = True
  for _ in range(60):
    w.aside += 2.0 * DT                                         # it goes the other way
    w.step()
    if w.module.state is None:
      break
  assert w.module.state is None and w.aside < 5.0


@pytest.mark.parametrize("two, kept", ((dict(dRel=6.0, vLead=0.0), True), (dict(dRel=30.0, vLead=6.0), False)))
def test_upstreams_second_lead_stays_when_it_asks_for_more(two, kept):
  w = World(stops_at=30.0, camera=dark(4.2, 5.4))
  w.two = NS(present=True, radar=True, yRel=0.0, radarTrackId=9, **two)
  out = [o for o in w.run(6, until=6.5) if o[1]]
  assert bool(out) is not kept
  assert (w.radard.radar_state.leadTwo is w.two) is kept


def test_never_behind_something_the_radar_has_nearer():
  w = World(stops_at=30.0, camera=dark(4.2, 5.4))
  w.run(4.6)
  assert w.module.lead
  one = w.radard.radar_state.leadOne
  one.present, one.radar, one.dRel = True, True, 5.0
  assert w.module._lead(w.radard.radar_state, w.model, w.v, 0.5) is None


@pytest.mark.parametrize("v", (0.2, 9.0))
def test_only_in_slow_turns(v):
  w = World(stops_at=30.0, camera=dark(4.2, 5.4))
  w.run(4.6)
  assert w.module.lead
  assert w.module._lead(w.radard.radar_state, w.model, v, 1.0) is None


def test_bad_data_forgets_and_says_nothing():
  def ready():
    w = World(stops_at=30.0, camera=dark(4.2, 5.4))
    w.run(4.6)
    assert w.module.lead
    return w
  for spoil in (lambda w: setattr(w.radard, "v_ego", float("nan")), lambda w: setattr(w.model, "leadsV3", []),
                lambda w: setattr(w.model.orientationRate, "z", []), lambda w: setattr(w.radard, "radar_state_valid", False),
                lambda w: w.sm.logMonoTime.__setitem__("modelV2", w.sm.logMonoTime["modelV2"] + 2_000_000_000)):
    w = ready()
    w.radard.radar_state.leadTwo = "upstream's"
    w.sm.logMonoTime["modelV2"] += 50_000_000
    spoil(w)
    w.module.update(w.radard, w.sm)
    assert w.module.lead is None and w.module.state is None and w.radard.radar_state.leadTwo == "upstream's"
  w = ready()
  w.model.position.x = [float("nan")] * 33
  w.sm.logMonoTime["modelV2"] += 50_000_000
  w.module.update(w.radard, w.sm)                               # no plan this frame: no place on it either
  assert w.module.lead is None or math.isfinite(w.module.lead["dRel"])


def test_other_cars_and_the_off_file(tmp_path):
  off = tmp_path / "no_turned_car"
  off.write_text("")
  for kw in (dict(cp=_cp(CAR.TOYOTA_CAMRY)), dict(off_path=str(off))):
    assert not any(o[1] for o in World(stops_at=30.0, camera=dark(4.2, 5.4), **kw).run(8))


def _radard():
  return pytest.importorskip("openpilot.selfdrive.controls.radard", exc_type=(ImportError, OSError))


def test_radard_sends_it():
  radard = _radard()
  from openpilot.cereal import log
  w = World(stops_at=30.0, camera=dark(4.2, 5.4))
  w.run(4.6)
  state = log.RadarState.new_message()
  state.leadTwo = w.module.lead
  assert state.leadTwo.present and not state.leadTwo.radar and state.leadTwo.radarTrackId == -1
  assert abs(state.leadTwo.dRel - w.module.lead["dRel"]) < 1e-3 and state.leadTwo.modelProb == 0.0
  assert tc.RADAR_TO_CAMERA == radard.RADAR_TO_CAMERA
  # a track as radard keeps it has every name we read
  track = radard.Track(3, 2.0, radard.KalmanParams(DT))
  track.update(12.0, 0.5, -1.0, 2.0)
  assert (track.identifier, track.dRel, track.yRel, track.vLead) == (3, 12.0, 0.5, 2.0)


def test_the_hook_is_in_place():
  source = inspect.getsource(_radard())
  main = source[source.index("def main()"):]
  assert "from openpilot.starpilot.system.starview.turned_car import TurnedCar  # fork" in source
  assert main.index("turned_car = TurnedCar(CP, cloudlog.event)") < main.index("RD.update(sm, sm['radarTracks'])")
  assert main.index("RD.update(sm, sm['radarTracks'])") < main.index("turned_car.update(RD, sm)") < main.index("RD.publish(pm)")


@pytest.mark.parametrize("personality", ("relaxed", "aggressive"))
def test_the_real_planner_stops_behind_it(personality):
  module = pytest.importorskip("openpilot.selfdrive.controls.lib.longitudinal_planner", exc_type=(ImportError, OSError))
  from openpilot.cereal import log
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import DRIVE, NOW, Frame

  def drive(ours):
    w = World(stops_at=30.0, camera=dark(4.2, 5.6))
    p, a, hardest = module.LongitudinalPlanner(_cp(), init_v=w.v), 0.0, 0.0
    for n in range(260):
      if w.lead_s - w.s - tc.RADAR_TO_CAMERA < 1.0:
        break
      w.step()
      frame, now, state = Frame(), NOW + n * 50_000_000, w.radard.radar_state
      cs = frame["carState"]
      cs.vEgo, cs.aEgo, cs.vCruise, cs.gearShifter, cs.standstill = float(w.v), float(a), 40., "drive", bool(w.v < .01)
      two = w.module.lead if ours else None
      for lead, seen in ((frame["radarState"].leadOne, state.leadOne if state.leadOne.present else None), (frame["radarState"].leadTwo, two)):
        lead.present = seen is not None
        if seen is not None:
          d, y, v_lead, radar = ((seen["dRel"], seen["yRel"], seen["vLead"], False) if isinstance(seen, dict) else
                                 (seen.dRel, seen.yRel, seen.vLead, seen.radar))
          lead.dRel, lead.yRel, lead.vLead, lead.vLeadK, lead.vRel, lead.aLeadK, lead.aLeadTau, lead.modelProb, lead.radar = (
            float(d), float(y), float(v_lead), float(v_lead), float(v_lead - w.v), 0., .3, 0. if lead is not frame["radarState"].leadOne else .9, radar)
      frame["selfdriveState"].experimentalMode, frame["selfdriveState"].personality = True, getattr(log.LongitudinalPersonality, personality)
      model = frame["modelV2"]
      model.action.desiredAcceleration, model.action.shouldStop = .2, False
      model.velocity.x, model.orientationRate.z = [float(w.v)] * 33, [0.] * 33
      frame.logMonoTime = dict.fromkeys(frame, now)
      p.update(frame, now_ns=now, drive_id=DRIVE)
      a += (p.output_a_target - a) * .2
      w.v = max(w.v + a * DT, 0.)
      hardest = min(hardest, a)
    return w.v, w.lead_s - w.s - tc.RADAR_TO_CAMERA, hardest

  v, gap, _ = drive(False)
  assert v > 2.0 and gap < 1.0                                  # upstream alone drives into it
  v, gap, hardest = drive(True)
  assert gap > 1.5 and v < 0.6 and hardest > -2.0
