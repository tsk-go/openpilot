"""comma's Parallax on the parallax branch (fork history 69): the choice modeld makes as it starts, comma's model files,
Galaxy's rows, the hooks, and the head driving through our glue (parallax_model.py) on generated Big rows - the eGPU
parts faked, comma's head and context real. comma's own head tests stay in selfdrive/modeld/parallax/tests."""
import hashlib
import io
import json
import os
import signal
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.cereal import log, messaging
from openpilot.starpilot.system.starview import parallax_mode

OPENPILOT = Path(__file__).resolve().parents[4]
PACKAGE = OPENPILOT / "selfdrive/modeld/parallax"

# comma's package as copied from its parallax branch at 621b2eada2 (V4.3.1): parallax_package.json has the first 16 hex of
# each file's SHA-256. Left out: reality/ (the Reality View, a picture for comma's own screen) and the tests that need
# comma's own modeld, UI, schema or Tesla (test_can, test_early, test_modeld, test_name, test_nav, test_plan, test_requests,
# test_reverse, test_scene, test_side, camera_host, camera_replay)


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
  monkeypatch.setattr(parallax_mode, "SETTINGS", str(tmp_path / "parallax.json"))
  monkeypatch.setattr(parallax_mode, "STATE", str(tmp_path / "parallax_state.json"))
  monkeypatch.setattr(parallax_mode, "STATUS", str(tmp_path / "status.json"))
  monkeypatch.setattr(parallax_mode, "DIR", str(tmp_path / "parallax"))
  monkeypatch.setattr(parallax_mode, "ON", False)
  return tmp_path


def fake_files(monkeypatch, root, contents=None):
  """Small stand-ins for comma's three files, their SHA-256 in FILES."""
  contents = contents or {name: name.encode() * 50 for name in parallax_mode.FILES}
  monkeypatch.setattr(parallax_mode, "FILES", {name: (hashlib.sha256(data).hexdigest(), len(data)) for name, data in contents.items()})
  return contents


def ready(monkeypatch, root):
  contents = fake_files(monkeypatch, root)
  assert parallax_mode.download(opener=lambda request, timeout: Response(contents[request.full_url.rsplit("/", 1)[1]]),
                                out=lambda *_: None)


class Response(io.BytesIO):
  def __init__(self, data, status=200):
    super().__init__(data)
    self.status = status


# --- comma's package ---

def test_the_package_is_commas_unchanged():
  manifest = json.loads((Path(__file__).parent / "parallax_package.json").read_text())
  found = {str(p.relative_to(PACKAGE)): hashlib.sha256(p.read_bytes()).hexdigest()[:16]
           for p in sorted(PACKAGE.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}
  assert found == manifest


# --- the files ---

def test_download_resumes_checks_and_stamps(files, monkeypatch):
  contents = fake_files(monkeypatch, files)
  assert not parallax_mode.files_ready()
  graph = parallax_mode.GRAPH
  part = Path(parallax_mode.DIR) / (graph + ".part")
  part.parent.mkdir(parents=True)
  part.write_bytes(contents[graph][:100])                  # a download cut off at 100 bytes
  asked = []

  def opener(request, timeout):
    name = request.full_url.rsplit("/", 1)[1]
    asked.append((name, request.headers.get("Range")))
    assert request.full_url == parallax_mode.URL.format(name=name) and parallax_mode.COMMIT in request.full_url
    if name == graph:
      return Response(contents[name][100:], status=206)
    return Response(contents[name])

  assert parallax_mode.download(opener=opener, out=lambda *_: None)
  assert (graph, "bytes=100-") in asked
  assert parallax_mode.files_ready()
  for name, data in contents.items():
    assert (Path(parallax_mode.DIR) / name).read_bytes() == data
  # a second run asks nothing
  asked.clear()
  assert parallax_mode.download(opener=opener, out=lambda *_: None) and asked == []
  # a changed file is not ready any more
  (Path(parallax_mode.DIR) / graph).write_bytes(b"x" * len(contents[graph]))
  assert not parallax_mode.files_ready()


def test_a_wrong_file_is_removed(files, monkeypatch):
  contents = fake_files(monkeypatch, files)
  bad = dict(contents)
  bad[parallax_mode.GRAPH] = b"y" * len(contents[parallax_mode.GRAPH])
  said = []
  assert not parallax_mode.download(opener=lambda request, timeout: Response(bad[request.full_url.rsplit("/", 1)[1]]),
                                    out=said.append)
  assert not (Path(parallax_mode.DIR) / parallax_mode.GRAPH).exists()
  assert not (Path(parallax_mode.DIR) / (parallax_mode.GRAPH + ".part")).exists()
  assert any("wrong file" in line for line in said)


def test_commas_files_are_pinned():
  assert parallax_mode.FILES[parallax_mode.GRAPH] == ("878e30aee913f0a35290feb86d0073cb3fd31aee6df7f92b7d68837baeec82cb", 766865004)
  assert parallax_mode.URL.startswith("https://media.githubusercontent.com/media/commaai/openpilot/" + parallax_mode.COMMIT)
  # the graph modeld checks is the one the package's taps describe
  from openpilot.selfdrive.modeld.parallax.vision.taps import CHECKPOINT, SCHEMA
  assert CHECKPOINT.startswith("f22e06e5") and SCHEMA == "parallax-v3-big-vision-1"


# --- the choice as modeld starts ---

def choose(**kwargs):
  kwargs.setdefault("env", {})
  kwargs.setdefault("agnos", True)
  kwargs.setdefault("egpu", lambda: True)
  return parallax_mode.choose(**kwargs)


def test_off_by_default_and_off_a_comma(files, monkeypatch):
  ready(monkeypatch, files)
  assert not choose()                                         # no setting: off
  parallax_mode.save_settings(head="v4")
  assert not choose(agnos=False)
  assert parallax_mode.state() == {}
  assert choose()
  assert "starting" in parallax_mode.state()


def test_not_without_the_files_or_the_egpu(files, monkeypatch):
  parallax_mode.save_settings(head="v4")
  assert not choose()                                         # no files
  ready(monkeypatch, files)
  t = [0.]
  def clock():
    return t[0]
  def sleep(s):
    t[0] += s
  assert not choose(egpu=lambda: False, clock=clock, sleep=sleep, wait_s=1.)
  assert t[0] >= 1. and "starting" not in parallax_mode.state()
  appears = iter([False, False, True])
  assert choose(egpu=lambda: next(appears), clock=clock, sleep=sleep, wait_s=1.)


def test_a_start_that_died_turns_it_off_until_chosen_again(files, monkeypatch):
  ready(monkeypatch, files)
  parallax_mode.save_settings(head="v4")
  assert choose()
  assert not choose()                                         # still "starting": modeld died before it loaded
  failed = parallax_mode.state()["failed"]
  assert "stopped before it loaded" in failed["why"]
  assert not choose()
  assert "Off since" in parallax_mode.status_line()
  owner = Owner()
  row = parallax_mode.rows(owner, True)[0]
  assert parallax_mode.apply(owner, request(owner, row, "V4"))     # chosen again: a new try
  assert "failed" not in parallax_mode.state() and choose()


def test_a_failed_start_comes_back_on_the_small_model_and_retries_next_drive(files, monkeypatch):
  ready(monkeypatch, files)
  parallax_mode.save_settings(head="v3")
  assert choose()
  parallax_mode._update_state(lambda s: s.update(load_error="RuntimeError: chestnut failed with 3"))
  # the manager's restart on the small model
  assert not choose(env={parallax_mode.SMALL_ONLY_ENV: "1"})
  current = parallax_mode.state()
  assert "starting" not in current and "failed" not in current
  assert current["last"]["why"] == "couldn't start: RuntimeError: chestnut failed with 3"
  assert choose()                                             # the next drive
  # a start that timed out says so
  assert not choose(env={parallax_mode.SMALL_ONLY_ENV: "1"})
  assert parallax_mode.state()["last"]["why"] == "couldn't start: loading took too long"


def test_turning_the_car_off_while_it_starts_is_not_a_failure(files, monkeypatch):
  ready(monkeypatch, files)
  parallax_mode.save_settings(head="v4")
  assert choose()
  with pytest.raises(KeyboardInterrupt):
    parallax_mode._sigint(signal.SIGINT, None)
  assert "starting" not in parallax_mode.state()
  assert choose()


def test_choose_never_raises(files, monkeypatch):
  monkeypatch.setattr(parallax_mode, "settings", lambda path=None: 1 / 0)
  assert not choose()


def test_startup_and_load(files, monkeypatch):
  selection = SimpleNamespace()
  assert parallax_mode.startup("lab", selection, False, "big") == ("lab", selection, False, "big")
  monkeypatch.setattr(parallax_mode, "ON", True)
  parallax_mode.save_settings(head="v4")
  from openpilot.starpilot.models.manager import RuntimeSelection
  lab, chosen, chestnut, requested = parallax_mode.startup(
    {"enabled": True}, RuntimeSelection(big_path=Path("x"), small_path=Path("y"), allow_big=False), False, "big")
  assert lab is None and chestnut and chosen.big_path is None and chosen.small_path is None and chosen.allow_big
  assert requested == "parallax-v4"
  # load: a failure is kept for the small-model restart to report, a success clears the start
  fake = types.ModuleType("openpilot.starpilot.system.starview.parallax_model")
  made = []

  class Model:
    def __init__(self, cam_w, cam_h, head, mic, host, root, side=True, aim=0., cabin=True):
      if head == "v3":
        raise RuntimeError("chestnut failed with 3")
      made.append((cam_w, cam_h, head, mic, root, side, aim, cabin))

    def warmup(self):
      made.append("warm")
  fake.ParallaxModelState = Model
  monkeypatch.setitem(sys.modules, fake.__name__, fake)
  parallax_mode._update_state(lambda s: s.update(starting=1.))
  parallax_mode.save_settings(head="v3")
  with pytest.raises(RuntimeError):
    parallax_mode.load(1928, 1208, {})
  assert parallax_mode.state()["load_error"] == "RuntimeError: chestnut failed with 3"
  parallax_mode.save_settings(head="v4", mic=False, side=False, aim=.2, cabin=False)
  assert isinstance(parallax_mode.load(1928, 1208, {}), Model)
  assert made == [(1928, 1208, "v4", False, parallax_mode.DIR, False, .2, False), "warm"]
  current = parallax_mode.state()
  assert "starting" not in current and "load_error" not in current and "loaded" in current


def test_lost_ends_the_process_for_the_small_model(files, monkeypatch):
  exits = []
  monkeypatch.setattr(parallax_mode.os, "_exit", lambda code: exits.append(code))
  parallax_mode.lost(SimpleNamespace(chestnut=True))          # not Parallax: StarPilot's own fallback
  assert exits == []
  try:
    raise RuntimeError("chestnut failed with 7")
  except RuntimeError:
    parallax_mode.lost(SimpleNamespace(parallax=True))
  from openpilot.starpilot.models.recovery import STARTUP_FALLBACK_EXIT
  assert exits == [STARTUP_FALLBACK_EXIT]
  assert "the eGPU failed while driving: RuntimeError: chestnut failed with 7" in parallax_mode.state()["last"]["why"]


def test_drive_never_raises_and_leaves_other_models_alone():
  prev = log.ModelDataV2.Action(desiredCurvature=.01)
  assert parallax_mode.drive(SimpleNamespace(chestnut=True), None, None, prev) is prev
  broken = SimpleNamespace(parallax=True, drive=lambda *args: 1 / 0)
  assert parallax_mode.drive(broken, None, None, prev) is prev
  parallax_mode.frame(SimpleNamespace(chestnut=True), None, None, None, True, True)       # nothing to do


def test_driving_now(files):
  assert not parallax_mode.driving_now()
  parallax_mode.write_status({"t": 100., "driving": True})
  assert parallax_mode.driving_now(now=101.)
  assert not parallax_mode.driving_now(now=103.)
  parallax_mode.write_status({"t": 100., "driving": False})
  assert not parallax_mode.driving_now(now=100.5)


# --- Galaxy ---

class Owner:
  def __init__(self, parked=True):
    from opendbc.car.car_helpers import interfaces
    from opendbc.car.toyota.values import CAR
    cp = interfaces[CAR.TOYOTA_SIENNA_4TH_GEN].get_non_essential_params(CAR.TOYOTA_SIENNA_4TH_GEN)
    cp.secOcKeyAvailable = True
    self.cp = cp.as_reader()
    self.parked = parked

  def vehicle_params(self):
    return self.cp

  def vehicle_fingerprint(self):
    return str(self.cp.carFingerprint)

  def authority(self, group):
    return group == "preferences" or (group == "parked_preferences" and self.parked)


def request(owner, row, value, **changes):
  fields = {"key": row.key, "value": value, "expected": row.source, "vehicle_fingerprint": owner.vehicle_fingerprint(),
            "capability": row.capability, "related_source": None, "dependencies": (), "display_unit": "", "direction": 0}
  fields.update(changes)
  return SimpleNamespace(**fields)


def test_galaxy_rows(files, monkeypatch):
  owner = Owner()
  head, mic, side, cabin, aim = parallax_mode.rows(owner, True)
  assert (cabin.key, cabin.value, cabin.choices, cabin.default_value) == (parallax_mode.CABIN_KEY, "On", ("Off", "On"), "On")
  assert (aim.key, aim.value, aim.choices, aim.default_value) == (parallax_mode.AIM_KEY, "Off", ("Off", "0.1 s", "0.2 s", "0.3 s"), "Off")
  assert (side.key, side.value, side.choices, side.default_value) == (parallax_mode.SIDE_KEY, "On", ("Off", "On"), "On")
  assert (head.key, head.label, head.value, head.choices, head.default_value) == (
    parallax_mode.KEY, "Parallax (comma experiment)", "Off", ("Off", "V3", "V4"), "Off")
  assert (mic.key, mic.value, mic.choices, mic.default_value) == (parallax_mode.MIC_KEY, "On", ("Off", "On"), "On")
  assert head.available and mic.available
  assert "Model files not downloaded yet" in head.reason and "parallax_mode download" in head.reason
  assert not parallax_mode.apply(owner, request(owner, head, "V5"))
  assert not parallax_mode.apply(owner, request(owner, head, "V4", expected=b"V3"))
  assert parallax_mode.apply(owner, request(owner, head, "V4"))
  assert parallax_mode.apply(owner, request(owner, mic, "Off"))
  assert parallax_mode.apply(owner, request(owner, side, "Off"))
  assert parallax_mode.settings()["cabin"]
  assert parallax_mode.apply(owner, request(owner, cabin, "Off"))
  assert not parallax_mode.apply(owner, request(owner, aim, "0.5 s"))
  assert parallax_mode.apply(owner, request(owner, aim, "0.2 s"))
  assert parallax_mode.settings() == {"head": "v4", "mic": False, "side": False, "cabin": False, "aim": .2}
  head, mic, side, cabin, aim = parallax_mode.rows(owner, True)
  assert head.value == "V4" and mic.value == side.value == cabin.value == "Off" and aim.value == "0.2 s"
  ready(monkeypatch, files)
  assert "Model files ready." in parallax_mode.rows(owner, True)[0].reason


def test_galaxy_rows_parked_only(files):
  owner = Owner(parked=False)
  rows = parallax_mode.rows(owner, True)
  assert len(rows) == 5 and not any(row.available for row in rows)
  head = rows[0]
  assert not parallax_mode.apply(owner, request(owner, head, "V4"))
  assert parallax_mode.settings()["head"] == "off"


def test_ssh_commands(files, capsys):
  assert parallax_mode.main(["v4"]) == 0 and parallax_mode.settings()["head"] == "v4"
  assert parallax_mode.main(["mic", "off"]) == 0 and not parallax_mode.settings()["mic"]
  assert parallax_mode.main(["side", "off"]) == 0 and not parallax_mode.settings()["side"]
  assert parallax_mode.main(["cabin", "off"]) == 0 and not parallax_mode.settings()["cabin"]
  assert parallax_mode.main(["aim", "0.2"]) == 0 and parallax_mode.settings()["aim"] == .2
  assert parallax_mode.main(["aim", "0.7"]) == 2 and parallax_mode.settings()["aim"] == .2
  assert parallax_mode.main(["status"]) == 0
  out = capsys.readouterr().out
  assert "Parallax: v4, microphone off, side view off, side windows off, aims ahead 0.2 s" in out and "not downloaded" in out
  assert parallax_mode.main(["what"]) == 2


# --- the hooks ---

def test_modeld_hooks_in_place():
  modeld = (OPENPILOT / "selfdrive/modeld/modeld.py").read_text()
  hooks = [
    "from openpilot.starpilot.system.starview import parallax_mode  # fork: comma's Parallax (the parallax branch)\n",
    "parallax_mode.ON = parallax_mode.choose()  # fork\n",
    "prepare_model_runtime('driving') if not parallax_mode.ON else None  # fork: Parallax runs on comma's own tinygrad\n",
    "from tinygrad.device import Buffer, Device\n",
    ("  CHESTNUT = laboratory_request is not None or selection.allow_big and selection.big_path is not None\n" +
     "  laboratory_request, selection, CHESTNUT, requested_model_id = parallax_mode.startup(  # fork: comma's Parallax\n" +
     "    laboratory_request, selection, CHESTNUT, requested_model_id)  # fork\n"),
    ("        big_stage = \"load\"\n        if parallax_mode.ON:  # fork: comma's Parallax\n" +
     "          m, prepared = parallax_mode.load(cam_w, cam_h, globals()), None  # fork\n" +
     "        elif laboratory_request is not None:  # fork: was if\n"),
    "  if small_model is None and not parallax_mode.ON:  # fork: no small model beside Parallax (another tinygrad)\n",
    "    parallax_mode.frame(model, sm, meta_main, meta_extra, use_extra_client, extrinsics_calibration_seen)  # fork\n",
    "    except Exception:\n      parallax_mode.lost(model)  # fork: no small model beside Parallax: modeld restarts on it\n",
    ("      modelv2_send.modelV2.big = model.chestnut\n" +
     "      prev_action = parallax_mode.drive(model, modelv2_send, sm, prev_action)  # fork: Parallax's steering and gas / brake\n"),
    "      fill_driving_model_data(drivingdata_send, modelv2_send)\n",
  ]
  at = [modeld.index(hook) for hook in hooks]
  assert at == sorted(at)                                     # in this order: the choice before tinygrad is imported


def test_galaxy_hooks_in_place():
  owner = (OPENPILOT / "starpilot/ui/feature_settings_owner.py").read_text()
  assert ("      rows.extend(turn_lead.rows(self, configurable))  # fork\n" +
          "      from openpilot.starpilot.system.starview import parallax_mode  # fork: comma's Parallax (parallax branch)\n" +
          "      rows.extend(parallax_mode.rows(self, configurable))  # fork\n") in owner
  assert ('    if key in ("starview:parallax", "starview:parallax_mic", "starview:parallax_side", "starview:parallax_cabin",  # fork\n' +
          '               "starview:parallax_aim"):  # fork\n' +
          "      from openpilot.starpilot.system.starview import parallax_mode  # fork\n" +
          "      return parallax_mode.apply(self, request)  # fork\n") in owner


def test_our_turn_fixes_step_aside_under_parallax(monkeypatch, files):
  from opendbc.car.car_helpers import interfaces
  from opendbc.car.toyota.values import CAR
  from openpilot.starpilot.system.starview.turn_curve import TurnCurve
  from openpilot.starpilot.system.starview.turn_finish import TurnFinish
  from openpilot.starpilot.system.starview.turn_hold import TurnHold
  from openpilot.starpilot.system.starview.turn_lead import TurnLead
  cp = interfaces[CAR.TOYOTA_SIENNA_4TH_GEN].get_non_essential_params(CAR.TOYOTA_SIENNA_4TH_GEN)
  made = []
  for on in (False, True):
    monkeypatch.setattr(parallax_mode, "ON", on)
    fixes = (TurnCurve(cp, live=False, path=str(files / "tc")), TurnHold(cp, live=False, path=str(files / "th")),
             TurnFinish(cp, live=False, on_path=str(files / "tf_on")), TurnLead(cp, live=False, setting_path=str(files / "tl")))
    made.append(tuple(fix.supported for fix in fixes))
    for fix in fixes:
      getattr(fix, "close", lambda: None)()
  assert made == [(True,) * 4, (False,) * 4]


def test_low_speed_smoothing_steps_aside_while_parallax_steers(monkeypatch, files):
  from opendbc.car.car_helpers import interfaces
  from opendbc.car.toyota.values import CAR
  from openpilot.starpilot.lateral import low_speed_smoothing
  cp = interfaces[CAR.TOYOTA_SIENNA_4TH_GEN].get_non_essential_params(CAR.TOYOTA_SIENNA_4TH_GEN)
  lss = low_speed_smoothing.LowSpeedSmoothing(cp, live=False, path=str(files / "lss_off"))
  waits = iter([False, True])
  monkeypatch.setattr(lss._stop, "wait", lambda s: next(waits))
  parallax_mode.write_status({"t": parallax_mode._wall(), "driving": True})
  lss._run()
  assert not lss.on
  parallax_mode.write_status({"t": 0., "driving": True})
  waits = iter([False, True])
  monkeypatch.setattr(lss._stop, "wait", lambda s: next(waits))
  lss._run()
  assert lss.on


# --- the head driving through our glue (comma's head and context real, the eGPU faked) ---

class SM(dict):
  def __init__(self, v=5., curvature=.002, calibrated=True, gear="drive"):
    car_state = SimpleNamespace(vEgo=v, leftBlinker=False, rightBlinker=False, leftBlindspot=False, rightBlindspot=False,
                                gearShifter=gear)
    super().__init__(carState=car_state, controlsState=SimpleNamespace(curvature=curvature),
                     extrinsicsCalibration=SimpleNamespace(rpyCalib=[0., .02, 0.]),
                     deviceState=SimpleNamespace(deviceType="tici", memoryUsagePercent=77), narrowRoadCameraState=SimpleNamespace(sensor="ar0231"),
                     driverMonitoringState=SimpleNamespace(isRHD=False))
    self.updated = {"extrinsicsCalibration": calibrated, "deviceState": True}
    self.seen = {"narrowRoadCameraState": True, "deviceState": True}

    self.ok = {"carState": True, "controlsState": True}

  def all_checks(self, services):
    return False      # as in StarPilot's modeld: its SubMaster expects these at 100 Hz, modeld reads at 20

  def all_alive(self, services):
    return all(self.ok[s] for s in services)

  def all_valid(self, services):
    return all(self.ok[s] for s in services)


def fake_model(monkeypatch, head):
  from openpilot.selfdrive.modeld.parallax.audio import AudioBuffer
  from openpilot.selfdrive.modeld.parallax.vision.taps import WIDTH
  from openpilot.starpilot.system.starview import parallax_model as pm
  monkeypatch.setattr(pm, "Device", {"FAKE": SimpleNamespace(error_state=SimpleNamespace(host=SimpleNamespace(view=lambda fmt: [0])))})
  monkeypatch.setattr(pm, "STATUS_EVERY_S", 0.)
  m = object.__new__(pm.ParallaxModelState)
  m.runner = pm.make_runner(head)
  m.head_name, m.mic = m.runner.heads.name, False
  m.parallax_row = m.side_strips = m.rpy = m.frame_ctx = m.early = m.ahead = m.cabin_focal = None
  m.run_window = m.launch = m.next_launch = None
  m.whole_pictures, m.processes, m.room = 0, {}, pm.Room(())
  m.views = {k: pm.deque(maxlen=pm.VIEW_FRAMES) for k in ("side_seen", "windows_seen")}
  monkeypatch.setattr(pm.Ahead, "CORE", min(os.sched_getaffinity(0)))
  m.audio_buffer, m.audio_sock, m.alert_sock, m.audio_msgs, m.audio_t_read, m.audio = AudioBuffer(), None, None, None, 0, None
  m.frames = m.drove = m.skipped = 0
  m.times, m.status_t, m.side_on, m.last_frame_id = [], 0., True, None
  m.parts, m.part_now = {k: [] for k in pm.PARTS}, {}
  m.prev_desire = np.zeros(8, np.float32)
  m.aim, m.aim_peak = pm.Aim(0.), 0.
  m.vision_input_names, m.frame_copy_size = ('img', 'big_img'), 16
  m.frames_in = np.zeros((2, 16), np.uint8)
  m.npy = {'tfm': np.zeros((2, 3, 3), np.float32), 'desire': np.zeros((1, 8), np.float32),
           'traffic_convention': np.zeros((1, 2), np.float32), 'action_t': np.zeros((1, 2), np.float32)}
  m.copy_inputs = lambda: None
  m.run_warp, m.warp_inputs, m.input_queues, m.state_pairs = (lambda **kw: None), {}, {}, {}
  m.run_model = lambda output_buffers, **kw: None
  m.outputs = {'outputs': SimpleNamespace(device="FAKE")}
  m.row = np.zeros(WIDTH, np.float32)
  m.copy_outputs = lambda: SimpleNamespace(numpy=lambda: m.row[None].copy())
  m.output_slices = {}
  m.parser = SimpleNamespace(parse_outputs=lambda outputs: {"parsed": True})
  return m


def frame_inputs(desire=None):
  pulse = np.zeros(8, np.float32)
  if desire is not None:
    pulse[desire] = 1
  return {'desire_pulse': pulse, 'traffic_convention': np.array([1., 0.], np.float32),
          'action_t': np.array([.37651372, .525], np.float32)}


def one_frame(m, sm, i, *, publish=True, desire=None, wide_id=None):
  meta = SimpleNamespace(frame_id=i, timestamp_eof=i * 50_000_000, timestamp_sof=i * 50_000_000)
  wide_meta = SimpleNamespace(frame_id=i if wide_id is None else wide_id, timestamp_eof=meta.timestamp_eof, timestamp_sof=meta.timestamp_sof)
  parallax_mode.frame(m, sm, meta, wide_meta, True, True)
  wide = SimpleNamespace(data=np.zeros(1208 * 1928, np.uint8), stride=1928, height=1208, width=1928)
  bufs = {'img': SimpleNamespace(data=np.zeros(16, np.uint8)), 'big_img': wide}
  assert m.run(bufs, {'img': np.eye(3), 'big_img': np.eye(3)}, frame_inputs(desire)) == {"parsed": True}
  if not publish:
    return None
  send = messaging.new_message('modelV2')
  send.valid = True
  send.modelV2.frameId = i
  big = log.ModelDataV2.Action(desiredCurvature=.0123, desiredAcceleration=.4)
  send.modelV2.action = big
  return parallax_mode.drive(m, send, sm, big), send, big


@pytest.mark.parametrize("head", ["v4", "v3"])
def test_the_head_drives_after_its_warm_up(monkeypatch, files, head):
  m = fake_model(monkeypatch, head)
  sm = SM()
  drove = []
  for i in range(40):
    action, send, big = one_frame(m, sm, i)
    drives = action is not big
    drove.append(drives)
    if drives:
      assert send.modelV2.action.desiredCurvature == pytest.approx(action.desiredCurvature)
      assert send.modelV2.action.desiredAcceleration == pytest.approx(action.desiredAcceleration)
      assert np.isfinite([action.desiredCurvature, action.desiredAcceleration]).all()
    else:
      assert send.modelV2.action.desiredCurvature == pytest.approx(.0123)        # Big's own action meanwhile
  assert not any(drove[:25]) and all(drove[-5:])                # ~1.5 s warm-up, then the head drives
  if head == "v4":
    assert m.side_strips is not None                            # the wide camera's side strips are cut
  status = json.loads(Path(parallax_mode.STATUS).read_text())
  assert status["driving"] and status["head"] == m.head_name and status["frames"] == 40


def test_an_unsent_frame_is_held_and_the_head_goes_on(monkeypatch, files):
  m = fake_model(monkeypatch, "v4")
  sm = SM()
  for i in range(35):
    one_frame(m, sm, i)
  one_frame(m, sm, 35, publish=False)                           # vipc dropped: StarPilot sends no modelV2
  action, _, big = one_frame(m, sm, 36)
  assert action is not big


def test_no_frames_without_calibration(monkeypatch, files):
  m = fake_model(monkeypatch, "v4")
  sm = SM(calibrated=False)
  for i in range(40):
    action, _, big = one_frame(m, sm, i)
    assert action is big


def test_big_gets_lane_changes_only(monkeypatch, files):
  m = fake_model(monkeypatch, "v4")
  sm = SM()
  one_frame(m, sm, 0, publish=False, desire=log.Desire.turnLeft)
  assert not m.npy['desire'].any()                              # StarPilot's turn desires stay out
  one_frame(m, sm, 1, publish=False, desire=log.Desire.laneChangeRight)
  assert m.npy['desire'][0, log.Desire.laneChangeRight] == 1
  one_frame(m, sm, 2, publish=False, desire=log.Desire.laneChangeRight)
  assert not m.npy['desire'].any()                              # a pulse on its rising edge, as comma's


def test_an_egpu_error_raises_for_the_fallback(monkeypatch, files):
  from openpilot.starpilot.system.starview import parallax_model as pm
  m = fake_model(monkeypatch, "v4")
  monkeypatch.setattr(pm, "Device", {"FAKE": SimpleNamespace(error_state=SimpleNamespace(host=SimpleNamespace(view=lambda fmt: [5])))})
  with pytest.raises(RuntimeError, match="chestnut failed with 5"):
    one_frame(m, SM(), 0, publish=False)
  m = fake_model(monkeypatch, "v4")
  m.row[0] = np.nan
  with pytest.raises(RuntimeError, match="not finite"):
    one_frame(m, SM(), 0, publish=False)


def test_no_frames_with_car_state_or_controls_dead_or_invalid(monkeypatch, files):
  """modeld's SubMaster frequency check never passes there (Dec 20: drove 0 of 495 frames), so the head goes by
  alive and valid - and still drives nothing without them."""
  for dead in ("carState", "controlsState"):
    m = fake_model(monkeypatch, "v4")
    sm = SM()
    sm.ok[dead] = False
    for i in range(40):
      action, _, big = one_frame(m, sm, i)
      assert action is big


def test_status_says_where_the_time_goes_and_counts_skipped_frames(monkeypatch, files):
  m = fake_model(monkeypatch, "v4")
  sm = SM()
  for i in list(range(36)) + [38, 39]:                        # frames 36 and 37 never reached modeld
    one_frame(m, sm, i)
  status = json.loads(Path(parallax_mode.STATUS).read_text())
  assert status["skipped"] == 2
  assert set(status["parts_ms"]) == {"enqueue", "in_wait", "side", "audio", "head", "big_left", "finish"}
  assert status["frame_ms"]["p50"] >= 0.


def test_side_view_off(monkeypatch, files):
  m = fake_model(monkeypatch, "v4")
  m.side_on = False
  sm = SM()
  for i in range(40):
    action, _, big = one_frame(m, sm, i)
  assert m.side_strips is None and action is not big           # no strips cut, the head still drives (without side cells)
  assert json.loads(Path(parallax_mode.STATUS).read_text())["side"] is False


def test_aiming_ahead_through_the_glue(monkeypatch, files):
  from openpilot.starpilot.system.starview import parallax_aim
  m = fake_model(monkeypatch, "v4")
  m.aim = parallax_aim.Aim(.2)
  sm = SM()
  for i in range(40):
    action, send, big = one_frame(m, sm, i)
  assert action is not big and m.runner.aim_plan is not None          # V4's own plan is kept with its action
  own = m.runner.last_action["desiredCurvature"]
  assert action.desiredCurvature == pytest.approx(own + m.aim.added) and abs(m.aim.added) <= parallax_aim.MAX_ADD
  assert send.modelV2.action.desiredCurvature == pytest.approx(action.desiredCurvature)
  status = json.loads(Path(parallax_mode.STATUS).read_text())
  assert status["aim"] == .2 and status["aim_max"] <= parallax_aim.MAX_ADD
  calibrated_off = SM(calibrated=False)
  m2 = fake_model(monkeypatch, "v4")
  m2.aim = parallax_aim.Aim(.2)
  for i in range(5):
    one_frame(m2, calibrated_off, i)
  assert m2.aim.added == 0.                                            # not driving: nothing kept


# --- V4.3.1: nets in processes of their own, the second thread, one launch, reverse ---

class Net:
  """A side net / windows net process: it answers each job in the next frame, as comma's do."""
  takes_job = True

  def __init__(self, size, tokens=False, late=()):
    self.size, self.tokens, self.late, self.jobs, self.last = size, tokens, late, [], None

  def free(self):
    return True

  def enqueue(self, job, frame_id):
    self.jobs.append((frame_id, np.array(job.view(np.float64))))
    self.last = frame_id

  def collect(self, timeout=0.):
    last, self.last = self.last, None
    if last is None or last in self.late:
      return None
    answer = np.full(self.size, .01, np.float32)
    return (last, answer, np.zeros((50, 32), np.float32)) if self.tokens else (last, answer)


def with_nets(m, **late):
  from openpilot.selfdrive.modeld.parallax.heads import v4
  from openpilot.selfdrive.modeld.parallax.vision import sidenet
  m.runner.side_net = Net(sidenet.answer_size(sidenet.side_weights(v4.weights())), tokens=True, late=late.get("side", ()))
  m.runner.cabin_net = Net(sidenet.answer_size(sidenet.cabin_weights(v4.weights())), late=late.get("cabin", ()))
  return m


def test_the_weights_have_the_side_net_and_the_windows():
  from openpilot.selfdrive.modeld.parallax.heads import v4
  from openpilot.selfdrive.modeld.parallax.vision.sidenet import has_cabin, has_net
  assert v4.NAME == "V4.3.1" and has_net() and has_cabin()


def test_the_side_view_and_the_windows_come_from_their_processes(monkeypatch, files):
  from openpilot.common.transformations.camera import DEVICE_CAMERAS
  dc = DEVICE_CAMERAS[("tici", "ar0231")]
  m = with_nets(fake_model(monkeypatch, "v4"))
  sm = SM()
  for i in range(40):
    action, _, big = one_frame(m, sm, i, wide_id=i + 7)          # the wide camera counts its own frames
  assert action is not big
  side, cabin = m.runner.side_net, m.runner.cabin_net
  assert [f for f, _ in side.jobs] == [f for f, _ in cabin.jobs] == list(range(40))
  frame_id, job = side.jobs[-1]
  assert tuple(job[:2]) == (39, 46) and job[2:5] == pytest.approx([0., .02, 0.]) and np.array_equal(job[5:].reshape(3, 3), dc.wide_road.intrinsics)
  frame_id, job = cabin.jobs[-1]
  assert job[0] == 39 and job[1:4] == pytest.approx([0., .02, 0.]) and job[4] == dc.cabin.focal_length
  assert m.runner.context.side_answer is not None and m.runner.context.cabin_inputs[0] is not None
  status = json.loads(Path(parallax_mode.STATUS).read_text())
  assert status["side_seen"] > 80 and status["windows_seen"] > 80 and status["launches"] == 3


def test_without_an_answer_the_head_drives_on_without_that_view(monkeypatch, files):
  m = with_nets(fake_model(monkeypatch, "v4"), side=range(100), cabin=range(100))      # both processes dead
  sm = SM()
  for i in range(40):
    action, _, big = one_frame(m, sm, i)
  assert action is not big and np.isfinite(action.desiredCurvature)
  assert m.runner.context.side_answer is None and not m.runner.context.cabin_inputs
  status = json.loads(Path(parallax_mode.STATUS).read_text())
  assert status["side_seen"] == 0 and status["windows_seen"] == 0


def test_a_broken_view_never_stops_the_frame(monkeypatch, files):
  m = with_nets(fake_model(monkeypatch, "v4"))
  m.runner.side_net.collect = m.runner.cabin_net.collect = lambda timeout=0.: 1 / 0
  sm = SM()
  for i in range(40):
    action, _, big = one_frame(m, sm, i)
  assert action is not big


def test_the_second_thread_changes_nothing(monkeypatch, files):
  """The last Big row and the sound are added in a second thread; however late it is, the head steers the same."""
  from openpilot.starpilot.system.starview import parallax_model as pm

  class Same:
    def start(self, *parts):
      for part in parts:
        part()

    def wait(self):
      pass

  class Slow(pm.Ahead):
    def start(self, *parts):
      super().start(lambda: time.sleep(.004), *parts)
  steered = []
  for ahead in (Same, Slow):
    m, rng, out = fake_model(monkeypatch, "v4"), np.random.default_rng(1), []
    m.ahead = ahead()
    sm = SM()
    for i in range(60):
      m.row = rng.normal(0, .1, m.row.shape).astype(np.float32)
      action, _, _ = one_frame(m, sm, i)
      out.append((action.desiredCurvature, action.desiredAcceleration))
    steered.append(out)
    assert m.runner.context.last_frame_id == 59
  assert steered[0] == steered[1] and len(set(steered[0])) > 20


def test_the_second_thread_is_made_by_the_first_frame(monkeypatch, files):
  m = fake_model(monkeypatch, "v4")
  assert m.ahead is None
  one_frame(m, SM(), 0)
  assert m.ahead is not None and not m.ahead.busy
  import threading
  where, finish = [], m.runner.finish_ahead
  m.runner.finish_ahead = lambda: where.append(threading.current_thread().name) or finish()
  one_frame(m, SM(), 1)
  assert where == ["parallax-ahead"] and m.runner.kept_row is not None      # frame 0's row there, frame 1's waits for the next
  v3 = fake_model(monkeypatch, "v3")                            # V3 reads this frame's Big row: nothing to do ahead
  one_frame(v3, SM(), 0)
  assert v3.ahead is None


def test_reverse_takes_the_metres_back(monkeypatch, files):
  from openpilot.starpilot.system.starview import parallax_model as pm
  assert pm.signed_speed(SM(v=2.)["carState"]) == 2.
  assert pm.signed_speed(SM(v=2., gear="reverse")["carState"]) == -2.
  car_state = messaging.new_message('carState').carState         # the real message: Toyota's speed is never below 0
  car_state.vEgo, car_state.gearShifter = 1.5, 'reverse'
  assert pm.signed_speed(car_state) == -1.5
  car_state.gearShifter = 'drive'
  assert pm.signed_speed(car_state.as_reader()) == 1.5
  m = fake_model(monkeypatch, "v4")
  sm, back = SM(v=4.), SM(v=4., gear="reverse")
  for i in range(40):
    one_frame(m, sm, i)
  there = m.runner.context.history.distance
  for i in range(40, 60):
    one_frame(m, back, i)
  assert m.runner.context.history.distance < there - 3.


# the inputs of comma's Big graph (its metadata), and the places comma's one launch (vision/big_launch_1344x760) reads them at
BIG_INPUTS = {'new_img': ((2, 6, 128, 256), 'uint8'), 'desire': ((8,), 'float32'), 'traffic_convention': ((1, 2), 'float32'),
              'action_t': ((1, 2), 'float32'), 'state_img_q': ((2, 5, 6, 128, 256), 'uint8'), 'state_desire_q': ((132, 1, 8), 'float32')}
LAUNCH_OFFSETS = {'M_inv': 0, 'desire': 128, 'traffic_convention': 256, 'action_t': 384, 'start': 512, 'input_frame': 640}


def test_the_upload_is_laid_out_as_commas_one_launch_reads_it():
  from openpilot.selfdrive.modeld.parallax.vision.window import SIZES, window_bytes
  from openpilot.starpilot.system.starview import parallax_model as pm
  from openpilot.system.camerad.cameras.nv12_info import get_nv12_info
  m = object.__new__(pm.ParallaxModelState)
  stride, y_height, uv_height, _ = get_nv12_info(1344, 760)
  m.cam, m.frame_copy_size, m.model_device = (1344, 760, stride, y_height), stride * (y_height + uv_height), 'CPU'
  m.vision_input_names = ('img', 'big_img')
  m.input_shapes = {name: (shape, np.dtype(dtype)) for name, (shape, dtype) in BIG_INPUTS.items()}
  m.state_pairs = {name: f'next_{name}' for name in BIG_INPUTS if name.startswith('state_')}
  m.run_window = object()
  m.pack_inputs()
  assert m.offsets == LAUNCH_OFFSETS and set(m.window_inputs) == {'input_frame', 'M_inv', 'start'}
  assert m.packed_input.nbytes == 640 + sum(window_bytes(size) for size in SIZES)
  # both pictures' windows land behind the inputs, and one that doesn't fit says so
  rng = np.random.default_rng(0)
  bufs = {name: SimpleNamespace(data=rng.integers(0, 255, m.frame_copy_size, dtype=np.uint8)) for name in m.vision_input_names}
  from openpilot.common.transformations.camera import DEVICE_CAMERAS
  from openpilot.common.transformations.model import get_warp_matrix
  dc = DEVICE_CAMERAS[("mici", "os04c10")]
  m.npy['tfm'][0] = get_warp_matrix(np.zeros(3), dc.narrow_road.intrinsics, False)
  m.npy['tfm'][1] = get_warp_matrix(np.zeros(3), dc.wide_road.intrinsics, True)
  assert m.cut_windows(bufs)
  row, col = m.npy['start'][0]
  picture = bufs['img'].data.reshape(-1, stride)
  first = m.packed_input[640:640 + SIZES[0][0] * SIZES[0][1]].reshape(SIZES[0])
  assert np.array_equal(first, picture[row:row + SIZES[0][0], col:col + SIZES[0][1]])
  m.npy['tfm'][0] = np.diag([3., 3., 1.])
  assert not m.cut_windows(bufs)
  # a camera without comma's window file: the whole pictures, as before
  m.run_window = None
  m.pack_inputs()
  assert m.packed_input.nbytes == 512 + 2 * m.frame_copy_size and m.warp_inputs['input_frame'].shape == (2, m.frame_copy_size)


def big_runs(monkeypatch, *, bad=0, window=True, one=True, fits=True):
  """The head's model on faked eGPU programs that count which way each frame went."""
  m = fake_model(monkeypatch, "v4")
  m.state_pairs = {'state_q': 'next_state_q'}
  a, b = np.zeros(1), np.zeros(1)
  m.input_queues, m.outputs['next_state_q'] = {'state_q': a}, b
  ways, states = [], []

  def big(now, after, way):
    ways.append(way)
    states.append(float(now[0]))
    after[0] = now[0] + 1
  m.run_model = lambda output_buffers, state_q, new_img: big(state_q, output_buffers['next_state_q'], ways.pop())
  m.run_warp = lambda **kw: ways.append("whole")
  m.copy_frames, m.window_inputs = lambda: None, {}
  m.run_window = (lambda **kw: ways.append("window")) if window else None
  if one:
    m.launch, m.next_launch = lambda: big(a, b, "one"), lambda: big(b, a, "one")
  m.cut_windows = lambda bufs: m.fits
  m.fits = fits
  rows = iter([True] * bad + [False] * 1000)

  def output():
    row = m.row[None].copy()
    if next(rows):
      row[0, 0] = np.nan
    return SimpleNamespace(numpy=lambda: row)
  m.copy_outputs = output
  return m, ways, states


@pytest.mark.parametrize("window,one,way", [(True, True, "one"), (True, False, "window"), (False, False, "whole")])
def test_each_way_to_the_egpu(monkeypatch, files, window, one, way):
  m, ways, states = big_runs(monkeypatch, window=window, one=one)
  sm = SM()
  for i in range(4):
    one_frame(m, sm, i)
  assert ways == [way] * 4 and states == [0., 1., 2., 3.] and m.whole_pictures == 0


def test_a_picture_that_does_not_fit_goes_whole_and_the_state_goes_on(monkeypatch, files):
  m, ways, states = big_runs(monkeypatch)
  sm = SM()
  one_frame(m, sm, 0)
  m.fits = False
  one_frame(m, sm, 1)
  m.fits = True
  one_frame(m, sm, 2)
  assert ways == ["one", "whole", "one"] and states == [0., 1., 2.] and m.whole_pictures == 1


@pytest.mark.parametrize("one", [True, False])
def test_a_bad_output_is_run_again_from_the_same_state(monkeypatch, files, one):
  m, ways, states = big_runs(monkeypatch, bad=1, one=one)
  begun = []
  from openpilot.starpilot.system.starview import parallax_model as pm
  begin = pm.parallax_begin
  monkeypatch.setattr(pm, "parallax_begin", lambda *args: begun.append(1) or begin(*args))
  sm = SM()
  one_frame(m, sm, 0)
  one_frame(m, sm, 1)
  assert states == [0., 0., 1.] and len(begun) == 2              # the head ran once a frame
  m, ways, states = big_runs(monkeypatch, bad=2, one=one)
  with pytest.raises(RuntimeError, match="not finite"):
    one_frame(m, sm, 0)
  assert states == [0., 0.]


def test_the_glue_follows_commas_modeld():
  """The programs' settings and the switches of the processes, read from our glue: they are only made for V4 and its rows."""
  text = (OPENPILOT / "starpilot/system/starview/parallax_model.py").read_text()
  assert 'side_process = SideProcess() if head == "v4" and side and has_net() else None' in text
  assert 'cabin_process = CabinProcess() if head == "v4" and cabin and has_cabin() else None' in text
  assert text.index("CabinProcess() if head") < text.index("jits = load_graph(")           # they load beside Big
  assert "from openpilot.starpilot.system.starview.parallax_views import CabinProcess, Room, SideProcess\n" in text   # ours, patient
  assert 'self.processes = {"side": side_process, "windows": cabin_process}' in text
  assert 'self.room = Room((cabin_process, side_process))' in text                          # the windows go first
  mode = (OPENPILOT / "starpilot/system/starview/parallax_mode.py").read_text()
  assert "    model.warmup()\n    lean()\n" in mode
  assert text.count("clear_caches_when_idle(lower_and_compile(") == 3


def test_the_memory_used_reaches_the_views(monkeypatch, files):
  m = fake_model(monkeypatch, "v4")
  seen = []
  m.room = SimpleNamespace(update=seen.append)
  sm = SM()
  one_frame(m, sm, 0)
  sm["deviceState"].memoryUsagePercent = 91
  one_frame(m, sm, 1)
  sm.updated["deviceState"] = False
  one_frame(m, sm, 2)
  assert seen == [77, 91]
