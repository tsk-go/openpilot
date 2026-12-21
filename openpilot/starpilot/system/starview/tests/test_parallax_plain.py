"""tsk-go fork, parallax branch: Parallax's own path steered by StarPilot (parallax_plain) and aiming ahead (parallax_aim)."""
import time
from pathlib import Path

import numpy as np
import pytest

from openpilot.starpilot.system.starview import parallax_aim, parallax_mode, parallax_plain

OPENPILOT = Path(__file__).resolve().parents[4]


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
  monkeypatch.setattr(parallax_mode, "SETTINGS", str(tmp_path / "parallax.json"))
  monkeypatch.setattr(parallax_mode, "STATE", str(tmp_path / "parallax_state.json"))
  monkeypatch.setattr(parallax_mode, "STATUS", str(tmp_path / "status.json"))
  monkeypatch.setattr(parallax_mode, "DIR", str(tmp_path / "parallax"))
  return tmp_path


# --- which drives are plain ---

def test_chosen_only_with_a_head_its_files_and_no_failed_start(files, monkeypatch):
  ready = {"files": True}
  monkeypatch.setattr(parallax_mode, "files_ready", lambda root=None: ready["files"])
  assert not parallax_plain.chosen(agnos=True)                       # Off by default
  parallax_mode.save_settings(head="v4")
  assert parallax_plain.chosen(agnos=True)
  assert not parallax_plain.chosen(agnos=False)                      # off a comma: never
  ready["files"] = False
  assert not parallax_plain.chosen(agnos=True)
  ready["files"] = True
  parallax_mode._update_state(lambda s: s.update(failed={"time": 1, "why": "x"}))
  assert not parallax_plain.chosen(agnos=True)                       # off after a failed start, as modeld
  monkeypatch.setattr(parallax_mode, "settings", lambda path=None: 1 / 0)
  assert not parallax_plain.chosen(agnos=True)                       # never raises


def sienna():
  from opendbc.car.car_helpers import interfaces
  from opendbc.car.toyota.values import CAR
  return interfaces[CAR.TOYOTA_SIENNA_4TH_GEN].get_non_essential_params(CAR.TOYOTA_SIENNA_4TH_GEN)


# --- through the real controlsd on a 4th-gen Sienna ---

@pytest.fixture
def make_controls(tmp_path, monkeypatch):
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.starpilot.lateral import low_speed_smoothing as lss
  monkeypatch.setattr(lss, "OFF_FILE", str(tmp_path / "low_speed_smoothing_off"))
  made = []
  with OpenpilotPrefix():
    cp = sienna()
    cp.secOcKeyAvailable = True
    Params().put("CarParams", cp.to_bytes(), block=True)
    Params().put_bool("OpenpilotEnabledToggle", True)     # Turn Assist (on by default) needs it

    def make(plain):
      monkeypatch.setattr(parallax_plain, "chosen", lambda: plain)
      from openpilot.selfdrive.controls.controlsd import Controls
      c = Controls()
      c.aol_replay = False
      c.ordinary_axis_ack_required = False
      made.append(c)
      return c
    try:
      yield make
    finally:
      for c in made:
        c.low_speed_smoothing.close()


def steer(c, curvature, speed, frames=150):
  from openpilot.cereal import messaging
  for _ in range(frames):
    msgs = []
    m = messaging.new_message("carState")
    cs = m.carState
    cs.vEgo = cs.vEgoRaw = speed
    cs.canValid = True
    cs.cruiseState.enabled = True
    cs.gearShifter = "drive"
    msgs.append(m)
    m = messaging.new_message("selfdriveState")
    m.selfdriveState.enabled = m.selfdriveState.active = True
    msgs.append(m)
    m = messaging.new_message("modelV2")
    m.modelV2.action.desiredCurvature = curvature
    msgs.append(m)
    m = messaging.new_message("vehicleParameters")
    m.vehicleParameters.steerRatio, m.vehicleParameters.stiffnessFactor, m.vehicleParameters.valid = 15.0, 1.0, True
    msgs.append(m)
    m = messaging.new_message("lateralDelay")
    m.lateralDelay.lateralDelay = 0.3
    msgs.append(m)
    msgs.append(messaging.new_message("longitudinalPlan"))
    c.sm.update_msgs(time.monotonic_ns(), msgs)
    CC = c.state_control()[0]
    assert CC.latActive
  return c.desired_curvature


def test_parallaxs_path_is_steered_by_starpilot(make_controls, monkeypatch):
  from openpilot.starpilot.lateral import low_speed_smoothing
  from openpilot.starpilot.lateral.controller_selection import ControllerMode
  # a StarPilot curve layer between the model's curve and Lane Centering, made loud: it doubles the curve
  monkeypatch.setattr(low_speed_smoothing, "controls_curvature", lambda self, curvature, *a, **k: 2 * curvature)
  usual = make_controls(False)
  assert not usual.parallax_plain and usual.highway_smoothing_supported
  assert steer(usual, .004, 6.) == pytest.approx(.008)

  plain = make_controls(True)
  assert plain.parallax_plain
  # StarPilot's own steering, as on every drive (Dec 20 evening: comma's stock controller unwound turns pulling away)
  assert plain.LaC.controller_mode == ControllerMode.STARPILOT == usual.LaC.controller_mode
  assert plain.LaC.starpilot_extension is not None and plain.LaC.turn_assist is not None
  assert plain.lane_centering_host is not None and (plain.global_learning is None) == (usual.global_learning is None)
  assert not plain.highway_smoothing_supported
  assert steer(plain, .004, 6.) == pytest.approx(.004)                # Parallax's own curve, comma's limits after it
  assert plain.LaC.steer_max == usual.LaC.steer_max == pytest.approx(1.5)   # the flashed EPS's 2250 is untouched


def test_lane_centering_still_corrects_parallaxs_own_curve(make_controls, monkeypatch):
  from openpilot.starpilot.lateral import low_speed_smoothing
  from openpilot.starpilot.lateral.lane_centering import LaneCenteringRequest, LaneCenteringResult
  monkeypatch.setattr(low_speed_smoothing, "controls_curvature", lambda self, curvature, *a, **k: 2 * curvature)
  for plain, base in ((False, .008), (True, .004)):
    c = make_controls(plain)
    seen = []

    def update(obs, seen=seen):
      seen.append(obs.base_curvature)
      return LaneCenteringResult(obs.base_curvature + .001, .001, 1, "test")
    monkeypatch.setattr(c.lane_centering_host, "sample", lambda *a, **k: LaneCenteringRequest(None, None, 1.))
    monkeypatch.setattr(c.lane_centering_host, "inputs_need_refresh", lambda *a, **k: False)
    monkeypatch.setattr(c.lane_centering_controller, "update", update)
    monkeypatch.setattr(c.lane_centering_controller, "guard_applied", lambda model, b, candidate, *a: candidate)
    assert steer(c, .004, 6.) == pytest.approx(base + .001)
    assert seen[-1] == pytest.approx(base)                            # Lane Centering starts from Parallax's own curve


def test_controlsd_hooks_in_place():
  controls = (OPENPILOT / "selfdrive/controls/controlsd.py").read_text()
  for hook in (
    "from openpilot.starpilot.system.starview import parallax_plain  # fork: Parallax's path, StarPilot's steering (parallax branch)\n",
    ("    self.turn_assist_enabled = lambda: assist_enabled\n" +
     "    parallax_plain.startup(self)  # fork: Parallax's drive?\n"),
    ("    new_desired_curvature = parallax_plain.curvature(self, new_desired_curvature, model_action, CC)  # fork: Parallax's own path\n" +
     "    lane_base_curvature = new_desired_curvature\n"),
  ):
    assert controls.count(hook) == 1, hook
  assert "parallax_plain.selection(" not in controls                  # StarPilot's controller choice stays
  assert controls.index("self.global_learning = (") < controls.index("parallax_plain.startup(self)")
  assert controls.index("self.highway_smoothing_supported = lateral_supported(") < controls.index("parallax_plain.startup(self)")
  # after StarPilot's curve layers, before Lane Centering, the lane-change pacing and comma's clip_curvature
  before = controls[:controls.index("parallax_plain.curvature(")]
  for layer in ("low_speed_smoothing.controls_curvature(", "turn_unlock.departure_curvature(", "model_turn_assist.update(",
                "highway_correction_gain.update("):
    assert layer in before
  hook = controls.index("parallax_plain.curvature(")
  for step in ("result = self.lane_centering_controller.update(", "new_desired_curvature = limit_rate(v_ego, previous_curvature",
               "self.desired_curvature, curvature_limited = clip_curvature("):
    assert controls.count(step) == 1 and controls.index(step) > hook, step


# --- aiming ahead ---

def plan(curve_at):
  """A 6 s time plan at 8 m/s whose curve (1/m) at time t is curve_at(t)."""
  t = np.array([.25, .5, 1., 1.5, 2., 3., 4., 6., 8., 10.])
  fine = np.linspace(0, 10, 2001)
  heading = np.cumsum(np.r_[0., [curve_at(s) * 8. * (fine[1] - fine[0]) for s in fine[1:]]])
  x = np.cumsum(np.r_[0., np.cos(heading[1:]) * 8. * (fine[1] - fine[0])])
  y = np.cumsum(np.r_[0., np.sin(heading[1:]) * 8. * (fine[1] - fine[0])])
  idx = [int(round(s / (fine[1] - fine[0]))) for s in t]
  return np.column_stack((t, x[idx], y[idx], np.full(len(t), 8.), np.zeros(len(t)), np.degrees(heading[idx])))


def test_straight_and_steady_add_nothing():
  assert parallax_aim.lead(plan(lambda t: 0.), .2) == pytest.approx(0., abs=1e-6)
  assert parallax_aim.lead(plan(lambda t: .02), .2) == pytest.approx(0., abs=2e-4)     # a steady curve: already right
  assert parallax_aim.lead(None, .2) == 0. and parallax_aim.lead(plan(lambda t: .02), 0.) == 0.


def test_turning_in_starts_sooner_and_unwinding_too():
  turn_in = plan(lambda t: .01 * t)           # the curve grows 0.01 / m each second, right (+, openpilot's sign)
  assert parallax_aim.lead(turn_in, .2) == pytest.approx(.002, rel=.15)
  assert parallax_aim.lead(turn_in, .1) == pytest.approx(.001, rel=.15)
  unwind = plan(lambda t: max(.05 - .02 * t, 0.))
  assert parallax_aim.lead(unwind, .2) == pytest.approx(-.004, rel=.15)
  left = plan(lambda t: -.01 * t)
  assert parallax_aim.lead(left, .2) == pytest.approx(-.002, rel=.15)


def test_capped_and_nothing_standing():
  assert parallax_aim.lead(plan(lambda t: .5 * t), .3) == pytest.approx(parallax_aim.MAX_ADD)
  standing = plan(lambda t: .1)
  standing[:, 1:3] = 0.
  assert parallax_aim.lead(standing, .2) == 0.


def test_aim_off_is_commas_curve_and_on_is_smoothed():
  turn_in = plan(lambda t: .01 * t)
  off = parallax_aim.Aim(0.)
  assert off.apply(.03, turn_in) == .03
  on = parallax_aim.Aim(.2)
  first = on.apply(.03, turn_in)
  assert .03 < first < .03 + .002
  for _ in range(20):
    last = on.apply(.03, turn_in)
  assert last == pytest.approx(.032, rel=.05)
  assert on.apply(.03, None) < last                       # no plan: it eases back
  on.reset()
  assert on.added == 0.
  assert parallax_aim.Aim(.25).extra == 0.               # only the offered choices


def test_aim_reaches_the_head_from_its_setting():
  src = (OPENPILOT / "starpilot/system/starview/parallax_mode.py").read_text()
  assert 'aim=current["aim"]' in src
  glue = (OPENPILOT / "starpilot/system/starview/parallax_model.py").read_text()
  assert "action.desiredCurvature = self.aim.apply(own, getattr(self.runner, 'aim_plan', None))" in glue
  assert "runner.aim_plan = result.plan" in glue
