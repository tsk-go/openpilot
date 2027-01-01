"""A car standing in the turn (standing_car.py): a made-up corner, a car that stood behind it all along."""
import math
from types import SimpleNamespace as NS

import pytest

from openpilot.starpilot.system.starview import standing_car as sc
from openpilot.starpilot.system.starview import turned_car as tc
from openpilot.starpilot.system.starview.tests.test_turned_car import DT, World, _cp, straight, way

CAR_AT = 31.0       # m along the way: behind the corner


def faint(t0=0.0, t1=99.0, p=0.2, before=0.0, after=0.9):
  return lambda t: before if t < t0 else p if t < t1 else after


class Standing(World):
  """It stands there from the start; the radar sees it from `radar_s` on, a little beside its place, `driving` m/s."""
  def __init__(self, blinker="right", radar=lambda t: True, driving=0.0, beside=2.5, aside=0.0, **kw):
    super().__init__(**({"gap": CAR_AT - 12.0, "start": 12.0, "lead_v": 0.0, "v": 3.8, "camera": faint()} | kw))
    self.blinker, self.radar, self.driving, self.beside, self.aside = blinker, radar, driving, beside, aside
    self.radar_sees = False

  def step(self):
    x, y, h = self.road(self.s + self.v * DT, self.side)
    lx, ly, _ = self.road(self.lead_s, self.side)
    dx, dy = lx - x, ly + self.beside - y
    d, left = dx * math.cos(h) + dy * math.sin(h) - tc.RADAR_TO_CAMERA, dy * math.cos(h) - dx * math.sin(h)
    self.extra = ([NS(identifier=3, dRel=d, yRel=left, vRel=self.driving - self.v, vLead=self.driving)]
                  if self.radar(self.t) and d > 1 else [])
    return super().step()


def acting(w, seconds=3.0, until=3.0):
  return [o for o in w.run(seconds, until=until) if o[1]]


@pytest.mark.parametrize("side", (-1, 1))
def test_both_unsure_make_a_standing_car(side):
  w = Standing(blinker="right" if side < 0 else "left", side=side, beside=2.5 * side)
  out = acting(w)
  assert out and out[0][0] < 1.2                                  # as soon as it is a turn and both had it four looks long
  assert all(o[1]["vLead"] < o[3] and abs(o[1]["dRel"] - o[2]) < 3.0 and not o[1]["radar"] for o in out)
  assert w.events[0][1]["what"] == "start" and w.events[0][1]["kind"] == "standing"
  assert w.radard.radar_state.leadTwo is w.module.lead


def test_it_brakes_gently_while_unsure_and_harder_once_the_camera_is_sure():
  def ask(w):
    return max((o[3] - o[1]["vLead"]) ** 2 / (2 * max(o[1]["dRel"] - sc.SHORT_M, 0.5)) for o in acting(w))
  assert ask(Standing()) <= sc.BRAKE["maybe"] + 1e-6
  assert sc.BRAKE["maybe"] < ask(Standing(camera=faint(p=0.9))) <= sc.BRAKE["likely"] + 1e-6


@pytest.mark.parametrize("change", (
  dict(blinker=""),                                               # no blinker: a bend, standing cars beside the road
  dict(camera=faint(p=0.05)),                                     # the camera sees nothing there
  dict(radar=lambda t: False),                                    # the camera alone may be wrong, or it drives
  dict(camera=faint(p=0.9), radar=lambda t: False),
  dict(driving=3.0),                                              # the radar says it drives
  dict(beside=5.0),                                               # another car's point
  dict(aside=4.0),                                                # the camera's car stands beside our way
  dict(road=straight, gap=12.0),                                  # upstream's own business
  dict(v=7.5),
))
def test_nothing_without_both(change):
  assert not acting(Standing(**change))


def test_a_flicker_is_not_enough():
  assert not acting(Standing(radar=lambda t: round(t / DT) % 4 != 0))


def test_it_stays_while_the_camera_has_it_and_goes_when_nobody_does():
  seen = lambda t: t < 1.2                                        # noqa: E731
  w = Standing(radar=seen, camera=faint(t1=1.2, after=0.6))
  out = acting(w)
  assert out[-1][0] > 2.5
  w = Standing(radar=seen, camera=faint(t1=1.2, after=0.0))
  out = acting(w)
  assert 1.2 < out[-1][0] < 1.2 + sc.KEEP_S + 0.1
  unseen = [o for o in out if o[0] > 1.2 + sc.FRESH_S + DT]
  assert unseen and all((o[3] - o[1]["vLead"]) ** 2 / (2 * max(o[1]["dRel"] - 4, .5)) <= sc.BRAKE["unseen"] + 1e-6 for o in unseen)


def test_the_radars_own_car_comes_first():
  w = Standing()
  acting(w, seconds=1.5)
  assert w.module.lead
  one = w.radard.radar_state.leadOne
  one.present, one.radar, one.dRel = True, True, 6.0
  path = w.module._path(w.model)
  assert w.module._standing(w.radard, w.model, path, True, w.v, 0.5, DT) is None


def test_bad_data_and_the_off_file(tmp_path):
  off = tmp_path / "no_turned_car"
  off.write_text("")
  assert not acting(Standing(off_path=str(off)))
  w = Standing()
  acting(w, seconds=1.5)
  w.model.leadsV3[0].x = [float("nan")]
  w.sm.logMonoTime["modelV2"] += 50_000_000
  w.module.update(w.radard, w.sm)
  assert w.module.lead is None or math.isfinite(w.module.lead["dRel"])


def test_it_shares_turned_cars_frame():
  assert sc.RADAR_TO_CAMERA == tc.RADAR_TO_CAMERA and way(0.0)[:2] == (0.0, 0.0)


@pytest.mark.parametrize("personality", ("relaxed", "aggressive"))
def test_the_real_planner_stops_further_behind_it(personality):
  """The turn of the logs in miniature: the camera unsure, then sure but taking it for a car that drives; the radar late."""
  module = pytest.importorskip("openpilot.selfdrive.controls.lib.longitudinal_planner", exc_type=(ImportError, OSError))
  from openpilot.cereal import log
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import DRIVE, NOW, Frame

  def drive(ours):
    w = Standing(camera=faint(t1=1.6), radar=lambda t: t < 1.4, v=3.6)
    p, a, hardest = module.LongitudinalPlanner(_cp(), init_v=w.v), 0.0, 0.0
    for n in range(240):
      if w.lead_s - w.s - tc.RADAR_TO_CAMERA < 0.5:
        break
      w.step()
      frame, now = Frame(), NOW + n * 50_000_000
      d = w.lead_s - w.s - tc.RADAR_TO_CAMERA
      late = d < 5.5                                              # the radar holds it from here
      cs = frame["carState"]
      cs.vEgo, cs.aEgo, cs.vCruise, cs.gearShifter, cs.standstill = float(w.v), float(a), 40., "drive", bool(w.v < .01)
      leads = [(d, 0. if late else w.v, late) if w.camera(w.t) > .5 or late else None,
               (w.module.lead["dRel"], w.module.lead["vLead"], False) if ours and w.module.lead else None]
      for lead, seen in zip((frame["radarState"].leadOne, frame["radarState"].leadTwo), leads, strict=True):
        lead.present = seen is not None
        if seen is not None:
          lead.dRel, lead.vLead, lead.vLeadK, lead.vRel, lead.aLeadTau, lead.radar = (
            float(seen[0]), float(seen[1]), float(seen[1]), float(seen[1] - w.v), .3, bool(seen[2]))
      frame["selfdriveState"].experimentalMode, frame["selfdriveState"].personality = True, getattr(log.LongitudinalPersonality, personality)
      model = frame["modelV2"]
      model.action.desiredAcceleration, model.action.shouldStop = .3, False
      model.velocity.x, model.orientationRate.z = [float(w.v)] * 33, [0.] * 33
      frame.logMonoTime = dict.fromkeys(frame, now)
      p.update(frame, now_ns=now, drive_id=DRIVE)
      a += (p.output_a_target - a) * .2
      w.v = max(w.v + a * DT, 0.)
      hardest = min(hardest, a)
    return w.v, w.lead_s - w.s - tc.RADAR_TO_CAMERA, hardest

  (_, gap, hard), (v2, gap2, hard2) = drive(False), drive(True)
  assert v2 < 0.5 and gap2 > gap + 1.0 and gap2 > 3.0 and hard2 > hard
