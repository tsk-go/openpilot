"""comma's Parallax model on the eGPU (fork history 69; parallax_mode.py decides when, and is the only importer).

Mirrors comma's parallax branch (621b2ea, selfdrive/modeld/modeld.py; parallax-v3 before Dec 26) wherever it touches
the model: ModelState's load, inputs, run and output row (ParallaxModelState below, with comma's files from
parallax_mode.DIR and comma's own tinygrad), replay_graph's checks, the per-frame Parallax steps prepare_side,
prepare_side_view, prepare_cabin, parallax_begin, parallax_step and parallax_output, and its second thread Ahead -
without the fields of comma's schema this fork doesn't have (parallaxPlan, modelRequests, parallaxScene, parallaxHead:
only comma's UI reads them), without the map input (comma's own navigation makes it; the head runs without one) and
without comma's other experiments on that branch (the Model Y "fits", plan long, the lane-center offset, the Reality
View). Like comma's, Big gets lane-change desires only (Parallax reads the blinkers itself) and Big's own action drives
while the head warms up (1.5 s) or can't use a frame.

V4's side view and the car's windows in the driver camera are nets of their own on the comma's GPU, each in a process of
its own that comma's package starts and watches (vision/sidenet.py); an answer that is late or missing only means that
view is left out of that frame.

Its own here: frame() gathers what comma's main loop had at hand (calibration, camera match, the microphone), drive()
puts the head's action into the modelV2 message StarPilot's loop just filled, and a status file for Galaxy / SSH."""
import base64
import hashlib
import math
import pickle
import threading
import time
from collections import deque
from pathlib import Path
from queue import SimpleQueue

import numpy as np
from tinygrad import Context
from tinygrad.device import Device
from tinygrad.dtype import dtypes
from tinygrad.engine.jit import CapturedJit
from tinygrad.codegen.compile import lower_and_compile
from tinygrad.helpers import round_up
from tinygrad.tensor import Tensor
from tinygrad.uop.ops import UOp

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.realtime import set_core_affinity
from openpilot.common.swaglog import cloudlog
from openpilot.common.transformations.camera import DEVICE_CAMERAS
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.selfdrive.modeld.parse_model_outputs import Parser
from openpilot.selfdrive.modeld.parallax.audio import AudioBuffer
from openpilot.selfdrive.modeld.parallax.context.runtime import Context as ParallaxContext
from openpilot.selfdrive.modeld.parallax.context.v4 import V4Context
from openpilot.selfdrive.modeld.parallax.heads.head import Head as ParallaxHead
from openpilot.selfdrive.modeld.parallax.heads.v4 import V4Head
from openpilot.selfdrive.modeld.parallax.runner import ParallaxRunner
from openpilot.selfdrive.modeld.parallax.vision.cache_clear import clear_caches_when_idle
from openpilot.selfdrive.modeld.parallax.vision.launch import addresses_in_one_piece, launch_path, one_launch
from openpilot.selfdrive.modeld.parallax.vision.side import SideStrips
from openpilot.selfdrive.modeld.parallax.vision.sidenet import cabin_job, has_cabin, has_net, side_job
from openpilot.selfdrive.modeld.parallax.vision.taps import CHECKPOINT, SCHEMA, STOCK, WIDTH
from openpilot.selfdrive.modeld.parallax.vision.window import SIZES as WINDOW_SIZES, cut, window_bytes, window_start, window_warp_path
from openpilot.system.camerad.cameras.nv12_info import get_nv12_info
from openpilot.starpilot.system.starview import parallax_mode
from openpilot.starpilot.system.starview.parallax_aim import Aim
from openpilot.starpilot.system.starview.parallax_views import CabinProcess, Room, SideProcess

# comma's settings (modeld.py on its parallax branch)
PARALLAX_MAX_BRIDGE = 2      # up to this many skipped or invalid frames in a row are bridged, more restarts the warm-up
SIDE_CUT_LIMIT = .015        # s; on a comma four the cut takes 2.1 ms and the encode 4.4 ms (p99)
PARALLAX_SEEDS = (43,)       # V3: one predictor instead of the three-seed average, to stay inside the 50 ms frame budget
NOT_FINITE_RETRIES = 1       # the frame is run again on the big model before the fallback to the small one
LANE_CHANGES = (log.Desire.laneChangeLeft, log.Desire.laneChangeRight)
STATUS_EVERY_S = 1.
PARTS = ("enqueue", "in_wait", "side", "audio", "head", "big_left", "finish")
VIEW_FRAMES = 200            # the status says in how many of the last frames the side view / the windows had an answer


def spread(values) -> dict:
  ms = sorted(v * 1000. for v in values)
  if not ms:
    return {}
  return {"p50": round(ms[len(ms) // 2], 1), "p95": round(ms[int(len(ms) * .95)], 1), "max": round(ms[-1], 1)}


LOG_EVERY_S = 10.


def input_view(buffer, shape, dtype, offset) -> Tensor:
  view = buffer.view(math.prod(shape) * dtype.itemsize, offset).ensure_allocated()
  return Tensor(UOp.from_buffer(view, dtype)).reshape(shape)


def compile_copy(tensor: Tensor):
  fn, externs = Tensor.export(tensor)
  jit = CapturedJit(tensor, Tensor.compile(fn), externs, [], [], {})
  return lambda: jit([], {})


def load_graph(path: Path):
  """comma's replay_graph: only the measured augmented Big artifact, on the eGPU (comma's load_oob)."""
  sha, _size = parallax_mode.FILES[parallax_mode.GRAPH]
  with path.open('rb') as graph:
    if hashlib.file_digest(graph, 'sha256').hexdigest() != sha:
      raise ValueError('Unrecognized Parallax replay graph')
  with Context(DEV='USB+AMD:LLVM'):
    from tinygrad_repo.examples.openpilot.helpers import load_pickle
    jits = load_pickle(path, out_of_band=True)
  metadata = jits['metadata']['metadata']
  if (metadata['model_checkpoint'] != CHECKPOINT or metadata['parallax_schema'] != SCHEMA or
      tuple(jits['output_specs']['outputs'][0]) != (1, WIDTH)):
    raise ValueError('Incompatible Parallax replay graph')
  return jits


def make_runner(head: str) -> ParallaxRunner:
  if head == "v4":
    return ParallaxRunner(context=V4Context(max_bridge=PARALLAX_MAX_BRIDGE), heads=V4Head())
  return ParallaxRunner(context=ParallaxContext(max_bridge=PARALLAX_MAX_BRIDGE), heads=ParallaxHead(PARALLAX_SEEDS))


class _Throttle:
  def __init__(self):
    self.t = -1e9

  def due(self, every=LOG_EVERY_S) -> bool:
    now = time.monotonic()
    if now - self.t > every:
      self.t = now
      return True
    return False


SIDE_LOG, CABIN_LOG, DRIVE_LOG, AUDIO_LOG = _Throttle(), _Throttle(), _Throttle(), _Throttle()


def prepare_side(runner, strips, rpy, buf, frame_id):
  """comma's: cut the wide camera's side strips and encode them; after a failure or a slow cut, this frame without them."""
  start = time.monotonic()
  try:
    strips.calibrate(rpy)
    luma = np.frombuffer(buf.data, dtype=np.uint8, count=buf.stride * buf.height).reshape(buf.height, buf.stride)
    pair = strips.extract(luma[:, :buf.width], runner.side_wide)
    pair, wide = pair if runner.side_wide else (pair, None)
    runner.prepare_side(frame_id, pair, wide=wide, encode=time.monotonic() - start < SIDE_CUT_LIMIT)
  except Exception:
    if SIDE_LOG.due():
      cloudlog.exception('Parallax side strips failed')


def prepare_side_view(runner, *job):
  """comma's: the side view of a net with a process of its own; the process reads the wide camera. job: as sidenet.side_job"""
  try:
    runner.prepare_side_view(job[0], side_job(*job))
  except Exception:
    if SIDE_LOG.due():
      cloudlog.exception('Parallax side view failed')


def prepare_cabin(runner, frame_id, rpy, focal):
  """comma's: the car's windows in the driver camera; their process reads the camera. After a failure the model runs without them."""
  try:
    runner.prepare_cabin(frame_id, cabin_job(frame_id, rpy, focal))
  except Exception:
    if CABIN_LOG.due():
      cloudlog.exception('Parallax driver camera windows failed')


def signed_speed(car_state) -> float:
  """The head's distances count reverse as negative (comma's Model Y says so in vEgo; Toyota's vEgo is never below 0)."""
  speed = car_state.vEgo
  return -abs(speed) if str(getattr(car_state, 'gearShifter', '')) == 'reverse' else speed


def parallax_begin(runner, frame_id, timestamp_eof, car_state, curvature, valid, audio=None):
  """comma's: for a head that reads no output of this frame's Big run (V4), its forecast during the Big wait."""
  speed = signed_speed(car_state)
  if not (valid and math.isfinite(speed) and math.isfinite(curvature)):
    return False, None
  try:
    runner.set_blindspot(car_state.leftBlindspot, car_state.rightBlindspot)
    return True, runner.begin(frame_id, timestamp_eof, speed, curvature, car_state.leftBlinker, car_state.rightBlinker, audio=audio)
  except Exception:
    runner.reset()
    if DRIVE_LOG.due():
      cloudlog.exception('Parallax replay frame rejected')
    return False, None


def parallax_step(runner, frame_id, timestamp_eof, row, car_state, curvature, valid, audio=None, early=None) -> bool:
  """comma's: run the head on this frame. True while it drives: a new command, or its last one held through a short skip."""
  result = None
  speed = signed_speed(car_state)
  if early is not None:
    begun, forecast = early
    if begun:
      try:
        if valid and row is not None:
          runner.finish_later(row)
          result = forecast
        else:
          runner.finish_missing()
      except Exception:
        runner.reset()
        if DRIVE_LOG.due():
          cloudlog.exception('Parallax replay frame rejected')
  elif valid and row is not None and math.isfinite(speed) and math.isfinite(curvature):
    try:
      runner.set_blindspot(car_state.leftBlindspot, car_state.rightBlindspot)
      result = runner.step_output(frame_id, timestamp_eof, speed, curvature, car_state.leftBlinker, car_state.rightBlinker, row,
                                  audio=audio)
    except Exception:
      runner.reset()
      if DRIVE_LOG.due():
        cloudlog.exception('Parallax replay frame rejected')
  if result is not None:
    runner.last_action, runner.held = result.as_action(), 0
    runner.aim_plan = result.plan       # ours: the head's own plan, for parallax_aim (held with the action)
  elif runner.last_action is not None and runner.held < PARALLAX_MAX_BRIDGE:
    runner.held += 1      # hold the last command through a short skip: switching to Big's for one frame jerks the wheel
  else:
    runner.last_action = None
    runner.aim_plan = None
  return runner.last_action is not None


class Ahead:
  """comma's second thread: the last Big row and the audio features, on camerad's core while the frame's own thread waits for
  the upload to the eGPU. The forecast waits for them, so they change nothing but the time. Made at the first frame: a
  thread takes the scheduling of the one that makes it, and modeld is realtime only once its loop runs."""
  CORE = 6

  def __init__(self):
    self.work, self.done, self.busy = SimpleQueue(), SimpleQueue(), False
    threading.Thread(target=self._run, name='parallax-ahead', daemon=True).start()

  def _run(self):
    try:
      set_core_affinity([self.CORE])
    except OSError:
      pass
    while True:
      for part in self.work.get():
        try:
          part()
        except Exception:
          cloudlog.exception('Parallax: work ahead failed')
      self.done.put(None)

  def start(self, *parts):
    self.busy = True
    self.work.put(parts)

  def wait(self):
    if self.busy:
      self.done.get()
      self.busy = False


class ParallaxModelState:
  """comma's ModelState with Parallax (its parallax branch), on comma's files in `root`. StarPilot's loop uses it like its own
  ModelState: run(), vision_input_names, chestnut, model_id, npy, get_action_from_model (Big's own action)."""
  parallax = True
  lat_delay: float
  frame_drop_ratio: float

  def __init__(self, cam_w: int, cam_h: int, head: str, mic: bool, host: dict, root: str, side: bool = True, aim: float = 0.,
               cabin: bool = True):
    self.get_action_from_model = host['get_action_from_model']
    self.model_id = "parallax-" + head      # parallax_mode.model_id(), the requested model in its receipt
    root_path = Path(root)
    # the nets on the comma's own GPU make their graphs (~17 s) while Big loads, each in its process. They end with modeld
    side_process = SideProcess() if head == "v4" and side and has_net() else None
    cabin_process = CabinProcess() if head == "v4" and cabin and has_cabin() else None
    jits = load_graph(root_path / parallax_mode.GRAPH)
    self.runner = make_runner(head)
    self.head_name = self.runner.heads.name
    if side_process is not None:
      self.runner.side_net = side_process
    self.runner.cabin_net = cabin_process
    self.processes = {"side": side_process, "windows": cabin_process}
    self.room = Room((cabin_process, side_process))
    self.ahead = None
    self.mic = mic
    self.side_on = side       # the wide camera's side strips (parallax_mode's "side"; off: V4 without side cells, as comma's)
    self.aim = Aim(aim)       # parallax_mode's "aim": the Sienna's slower steering (parallax_aim; 0 = comma's curve)
    self.aim_peak = 0.
    self.parallax_row = None
    self.model_device = jits['input_specs']['new_img'][2]
    self.input_shapes = {name: (shape, np.dtype(dtype)) for name, (shape, dtype, _) in jits['input_specs'].items()}
    self.state_pairs = {name: f'next_{name}' for name in self.input_shapes if f'next_{name}' in jits['metadata']['output_shapes']}
    self.vision_input_names = ('img', 'big_img')
    self.output_slices = pickle.loads(base64.b64decode(jits['metadata']['metadata']['output_slices']))
    self.checkpoint = jits['metadata']['metadata'].get('model_checkpoint', '')

    self.prev_desire = np.zeros(ModelConstants.DESIRE_LEN, dtype=np.float32)
    self.chestnut = True

    stride, y_height, uv_height, _ = get_nv12_info(cam_w, cam_h)
    self.frame_copy_size = stride * (y_height + uv_height)
    self.cam = cam_w, cam_h, stride, y_height
    # the eGPU gets only the part of the pictures that the warp reads (window.py), and the whole ones for a transform that does not fit
    self.run_window = None
    if (window_path := window_warp_path(cam_w, cam_h)).is_file():
      try:
        with open(window_path, 'rb') as f:
          window = pickle.load(f)['run']
        window.captured._linear = clear_caches_when_idle(lower_and_compile(window.captured._linear))
        self.run_window = window
      except Exception:
        cloudlog.exception("parallax: the window warp does not load, whole pictures go to the eGPU")
    self.whole_pictures = 0
    self.pack_inputs()
    with open(root_path / f'big_driving_warp_{cam_w}x{cam_h}_tinygrad.pkl', 'rb') as f:
      self.run_warp = pickle.load(f)['run']
    self.run_warp.captured._linear = clear_caches_when_idle(lower_and_compile(self.run_warp.captured._linear))
    self.run_model = jits['run']
    self.run_model.captured._linear = clear_caches_when_idle(lower_and_compile(self.run_model.captured._linear))
    self.outputs = {name: Tensor(np.zeros(shape, dtype=dtype), device=device).realize() for name, (shape, dtype, device) in jits['output_specs'].items()}
    self.copy_outputs = compile_copy(self.outputs['outputs'].to('CPU'))
    # upload, warp and model in one launch: each launch costs 2.5 - 5 ms over USB. Without it, three as before
    self.launch = self.next_launch = None
    if self.run_window is not None and (path := launch_path(cam_w, cam_h)).is_file():
      try:
        shape, dtype = self.input_shapes['new_img']
        image = Tensor(np.zeros(shape, dtype=dtype), device=self.model_device).realize()
        buffers = {'upload': self.input_device, 'upload_host': self.input_host, 'new_img': image}
        buffers |= {name: self.input_queues[name] for name in self.state_pairs} | self.outputs
        self.launch, self.next_launch = one_launch(path, self.run_model, self.offsets, buffers, self.state_pairs)
      except Exception:
        cloudlog.exception("parallax: the one launch does not load, upload, warp and model go apart")
    self.parser = Parser()

    # per frame (frame())
    self.side_strips = None
    self.rpy = None
    self.cabin_focal = None
    self.frame_ctx = None
    self.early = None
    self.audio_buffer = AudioBuffer()
    self.audio_sock = messaging.sub_sock('rawAudioData', conflate=False) if mic else None
    self.alert_sock = messaging.sub_sock('selfdriveState', conflate=False) if mic else None
    self.audio_msgs = None
    self.audio_t_read = 0
    self.audio = None
    # status: where each frame's time goes, and frames the loop skipped
    self.frames = self.drove = 0
    self.times: list[float] = []
    self.parts: dict[str, list[float]] = {k: [] for k in PARTS}
    self.part_now: dict[str, float] = {}
    self.last_frame_id = None
    self.skipped = 0
    self.views = {k: deque(maxlen=VIEW_FRAMES) for k in ("side_seen", "windows_seen")}
    self.status_t = 0.

  # --- comma's ModelState ---

  def pack_inputs(self) -> None:
    # Pack host inputs into one upload to reduce USB transfer overhead for the eGPU.
    self.input_queues = {name: Tensor(np.zeros(shape, dtype=dtype), device=self.model_device).realize()
                         for name, (shape, dtype) in self.input_shapes.items() if name in self.state_pairs}
    shapes = {'tfm': (2, 3, 3)} | {name: shape for name, (shape, _) in self.input_shapes.items()
                                   if name not in self.state_pairs and name != 'new_img'}
    if self.run_window is not None:
      shapes['start'] = (2, 2)
    npy_size = sum(round_up(math.prod(shape) * 4, 128) for shape in shapes.values())
    window_sizes = [window_bytes(size) for size in WINDOW_SIZES]
    self.packed_input = np.zeros(npy_size + (2 * self.frame_copy_size if self.run_window is None else sum(window_sizes)), dtype=np.uint8)
    self.input_host = Tensor(self.packed_input, device='NPY')
    self.input_device = self.input_host.to(self.model_device)
    self.copy_inputs = compile_copy(self.input_device)
    self.copy_inputs()
    self.npy = {}
    offset = 0
    self.offsets = {'input_frame': npy_size}
    for name, shape in shapes.items():
      self.offsets['M_inv' if name == 'tfm' else name] = offset
      self.npy[name] = np.ndarray(shape, dtype=np.int32 if name == 'start' else np.float32, buffer=self.packed_input, offset=offset)
      self.input_queues[name] = input_view(self.input_device._buffer(), shape, dtypes.int32 if name == 'start' else dtypes.float32, offset)
      offset += round_up(self.npy[name].nbytes, 128)
    tfm = self.input_queues.pop('tfm')
    if self.run_window is None:
      self.frames_in = self.packed_input[npy_size:].reshape(2, self.frame_copy_size)
      self.warp_inputs = {'input_frame': input_view(self.input_device._buffer(), self.frames_in.shape, dtypes.uint8, npy_size), 'M_inv': tfm}
      return
    self.windows = np.split(self.packed_input[npy_size:], window_sizes[:1])
    self.window_inputs = {'input_frame': input_view(self.input_device._buffer(), (sum(window_sizes),), dtypes.uint8, npy_size), 'M_inv': tfm,
                          'start': self.input_queues.pop('start')}
    self.frames_in = np.zeros((2, self.frame_copy_size), dtype=np.uint8)
    self.frames_host = Tensor(self.frames_in, device='NPY')
    self.frames_device = self.frames_host.to(self.model_device)
    self.copy_frames = compile_copy(self.frames_device)
    self.copy_frames()
    self.warp_inputs = {'input_frame': input_view(self.frames_device._buffer(), self.frames_in.shape, dtypes.uint8, 0), 'M_inv': tfm}

  def cut_windows(self, bufs) -> bool:
    """the windows of both pictures into the upload. False: the whole pictures go, a transform needs more than its window"""
    width, height, stride, y_height = self.cam
    starts = [window_start(tfm, size, width, height) for tfm, size in zip(self.npy['tfm'], WINDOW_SIZES, strict=True)]
    for i, (key, start, size) in enumerate(zip(self.vision_input_names, starts, WINDOW_SIZES, strict=True)):
      if start is None:
        return False
      self.npy['start'][i] = start
      cut(self.windows[i], np.frombuffer(bufs[key].data, dtype=np.uint8, count=self.frame_copy_size), start, size, stride, y_height)
    return True

  def slice_outputs(self, model_outputs: np.ndarray, output_slices: dict[str, slice]) -> dict[str, np.ndarray]:
    return {k: model_outputs[np.newaxis, v] for k, v in output_slices.items()}

  def run(self, bufs, transforms, inputs, after_enqueue=None) -> dict[str, np.ndarray]:
    t_run = time.perf_counter()
    if self.frame_ctx is not None and getattr(self.runner.context, 'EARLY', False):
      if self.ahead is None:
        self.ahead = Ahead()
      self.ahead.start(self.runner.finish_ahead, self._audio_features)
    for i, key in enumerate(self.vision_input_names):
      self.npy['tfm'][i] = transforms[key]
    window = self.run_window is not None and self.cut_windows(bufs)
    if not window:
      if self.run_window is not None:
        self.whole_pictures += 1
      for i, key in enumerate(self.vision_input_names):
        np.copyto(self.frames_in[i], np.frombuffer(bufs[key].data, dtype=np.uint8, count=self.frame_copy_size))

    # comma's Parallax branch gives Big lane changes only: the head reads the blinkers itself, and Big's rows it was
    # trained on were made that way (StarPilot's turn desires - Turn Signal Guidance, the route, StarView - stay out)
    desire = np.zeros_like(inputs['desire_pulse'])
    for d in LANE_CHANGES:
      desire[d] = inputs['desire_pulse'][d]
    # Model decides when action is completed, so desire input is just a pulse triggered on rising edge
    desire[0] = 0
    self.npy['desire'][:] = np.where(desire - self.prev_desire > .99, desire, 0)
    self.prev_desire[:] = desire
    self.npy['traffic_convention'][:] = inputs['traffic_convention']
    self.npy['action_t'][:] = inputs['action_t']

    for attempt in range(NOT_FINITE_RETRIES + 1):
      if window and self.launch is not None:
        self.launch()
      else:
        self.copy_inputs()
        if window:
          self.input_queues['new_img'] = self.run_window(**self.window_inputs)
        else:
          if self.run_window is not None:
            self.copy_frames()
          self.input_queues['new_img'] = self.run_warp(**self.warp_inputs)
        self.run_model(output_buffers=self.outputs, **self.input_queues)
      if (err := Device[str(self.outputs['outputs'].device)].error_state.host.view(fmt='q')[0]):
        raise RuntimeError(f"chestnut failed with {err}")
      t_enqueued = time.perf_counter()
      if attempt == 0:
        if after_enqueue is not None:
          after_enqueue()
        self._during_big(bufs)
      t_cpu = time.perf_counter()
      model_output = self.copy_outputs().numpy()[0]
      t_big = time.perf_counter()
      if attempt == 0:
        self.part_now.update(enqueue=t_enqueued - t_run, in_wait=t_cpu - t_enqueued, big_left=t_big - t_cpu)
      if np.all(np.isfinite(model_output[:STOCK])):
        break
      # the queues are swapped only after a good run, so the next attempt starts from the same state
      cloudlog.error(f"parallax: big model output not finite, attempt {attempt + 1}")
    else:
      raise RuntimeError("model output not finite")
    for name, next_name in self.state_pairs.items():
      self.input_queues[name], self.outputs[next_name] = self.outputs[next_name], self.input_queues[name]
    self.launch, self.next_launch = self.next_launch, self.launch
    # Preserve raw taps before Parser modifies views in place.
    self.parallax_row = model_output.copy() if model_output.shape == (WIDTH,) else None
    return self.parser.parse_outputs(self.slice_outputs(model_output[:STOCK], self.output_slices))

  def warmup(self) -> None:
    dummy_frames = {k: np.zeros(self.frame_copy_size, dtype=np.uint8) for k in self.vision_input_names}
    eye = np.eye(3, dtype=np.float32)
    dims = {'desire_pulse': ModelConstants.DESIRE_LEN, 'traffic_convention': 2, 'action_t': 2}
    # the one launch in both orders of the states, then a transform that needs more than the window: the way of the whole pictures is ready too
    for tfm in (eye, eye, np.diag([3., 3., 1.]).astype(np.float32)) if self.run_window is not None else (eye,):
      with addresses_in_one_piece():
        self.run(dummy_frames, dict.fromkeys(self.vision_input_names, tfm), {k: np.zeros(v, dtype=np.float32) for k, v in dims.items()})
    self.whole_pictures = 0
    self.packed_input[:] = 0
    self.reset_queues()

  def reset_parallax(self) -> None:
    # Parallax context only. Big keeps its recurrent state, like the drives the head was trained on
    self.parallax_row = None
    self.early = None
    self.runner.reset()

  def reset_queues(self) -> None:
    self.reset_parallax()
    for key in self.state_pairs:
      self.input_queues[key].assign(0).realize()
    self.prev_desire[:] = 0

  # --- what comma's main loop had at hand ---

  def frame(self, sm, meta_main, meta_extra, use_extra_client: bool, calibration_seen: bool) -> None:
    """Before the run (parallax_mode.frame): calibration for the side strips, whether the head may use this frame,
    discontinuities, the microphone up to now."""
    self.t_frame = time.perf_counter()
    self.part_now = {}
    if self.ahead is not None:
      self.ahead.wait()       # done already, except after a run that failed
    if self.last_frame_id is not None and meta_main.frame_id > self.last_frame_id + 1:
      self.skipped += meta_main.frame_id - self.last_frame_id - 1
    self.last_frame_id = meta_main.frame_id
    if self.early is not None and self.early[0]:
      # the last frame's early forecast was never finished (no modelV2 sent for it): it is held as a skipped frame
      try:
        self.runner.finish_missing()
      except Exception:
        self.runner.reset()
    self.early = None
    if sm.updated["deviceState"]:
      self.room.update(sm["deviceState"].memoryUsagePercent)
    try:
      if sm.updated["extrinsicsCalibration"] and sm.seen['narrowRoadCameraState'] and sm.seen['deviceState']:
        self.rpy = np.array(sm["extrinsicsCalibration"].rpyCalib, dtype=np.float32)
        dc = DEVICE_CAMERAS[(str(sm['deviceState'].deviceType), str(sm['narrowRoadCameraState'].sensor))]
        self.cabin_focal = dc.cabin.focal_length
        if self.side_strips is None and use_extra_client and self.side_on:
          self.side_strips = SideStrips(dc.wide_road.intrinsics)
      cameras_match = bool(use_extra_client and abs(meta_main.timestamp_sof - meta_extra.timestamp_sof) <= 10_000_000)
      # comma's check is all_checks on a SubMaster told it is read at 20 Hz (model_submaster(frequency=20)); StarPilot's
      # modeld SubMaster isn't, so its frequency check expects carState / controlsState at their own 100 Hz and always
      # fails at modeld's 20 Hz (Dec 20 on the van: "drove": 0 of 495 frames) - alive and valid are the rest of it
      services = ['carState', 'controlsState']
      valid = bool(cameras_match and calibration_seen and self.rpy is not None and sm.all_alive(services) and
                   sm.all_valid(services) and math.isfinite(sm['controlsState'].curvature) and math.isfinite(sm['carState'].vEgo))
      self.runner.context.rhd = sm["driverMonitoringState"].isRHD
      try:
        if self.runner.context.discontinuous(meta_main.frame_id, meta_main.timestamp_eof):
          self.reset_parallax()
      except ValueError:
        self.reset_parallax()
        valid = False
      self.frame_ctx = (sm, meta_main.frame_id, meta_main.timestamp_eof, valid, cameras_match, meta_extra.frame_id)
    except Exception:
      self.frame_ctx = None
      if DRIVE_LOG.due():
        cloudlog.exception('Parallax frame inputs failed')
    # audio up to the moment the frame's car state is read, as in training; features made during the Big wait
    self.audio = None
    self.audio_t_read = time.monotonic_ns()
    try:
      self.audio_msgs = (messaging.drain_sock(self.audio_sock), messaging.drain_sock(self.alert_sock)) if self.mic else None
    except Exception:
      self.audio_msgs = None

  def _audio_features(self):
    if not self.mic:
      return None
    try:
      self.audio = None if self.audio_msgs is None else self.audio_buffer.step(self.audio_msgs[0], self.audio_msgs[1],
                                                                               self.audio_t_read, cloudlog.error)
    except Exception:
      self.audio = None
      if AUDIO_LOG.due():
        cloudlog.exception('Parallax audio failed')
    if self.audio_msgs is None or self.audio is None:
      self.audio_buffer.reset()
    return self.audio

  def _during_big(self, bufs) -> None:
    """comma's work in the GPU wait: the side view and the windows, the audio features, then V4's whole forecast."""
    if self.frame_ctx is None:
      return
    sm, frame_id, eof, valid, cameras_match, wide_id = self.frame_ctx
    t0 = time.perf_counter()
    if getattr(self.runner.heads, 'side', None) is not None and self.side_strips is not None and cameras_match:
      if getattr(self.runner.side_net, 'takes_job', False):
        prepare_side_view(self.runner, frame_id, wide_id, self.rpy, self.side_strips.intrinsics)
      else:
        prepare_side(self.runner, self.side_strips, self.rpy, bufs['big_img'], frame_id)
    if self.runner.cabin_net is not None and self.rpy is not None:
      prepare_cabin(self.runner, frame_id, self.rpy, self.cabin_focal)
    t1 = time.perf_counter()
    early_mode = getattr(self.runner.context, 'EARLY', False)
    if early_mode and self.ahead is not None:
      self.ahead.wait()
      audio = self.audio      # made in the second thread, with the last frame's Big row added
    else:
      audio = self._audio_features()
    t2 = time.perf_counter()
    if early_mode:
      self.early = parallax_begin(self.runner, frame_id, eof, sm['carState'], sm['controlsState'].curvature, valid, audio)
      if self.early[1] is not None:       # not while the head warms up
        context = self.runner.context
        self.views["side_seen"].append(getattr(context, 'side_answer', None) is not None)
        cabin = getattr(context, 'cabin_inputs', None)
        self.views["windows_seen"].append(cabin is not None and cabin[0] is not None)
    self.part_now.update(side=t1 - t0, audio=t2 - t1, head=time.perf_counter() - t2)

  def drive(self, modelv2_send, sm, prev_action):
    """After StarPilot's loop filled modelV2 with Big's action: the head's action in its place while it drives."""
    drives = False
    if self.frame_ctx is not None:
      _sm, frame_id, eof, valid, _cameras, _wide = self.frame_ctx
      early, self.early = self.early, None
      early = (False, None) if early is None and getattr(self.runner.context, 'EARLY', False) else early
      t0 = time.perf_counter()
      drives = parallax_step(self.runner, frame_id, eof, self.parallax_row, sm['carState'], sm['controlsState'].curvature,
                             valid and modelv2_send.valid, self.audio, early)
      self.part_now['finish'] = time.perf_counter() - t0
    self.frames += 1
    action = prev_action
    if drives:
      self.drove += 1
      action = log.ModelDataV2.Action(**self.runner.last_action)
      own = action.desiredCurvature
      action.desiredCurvature = self.aim.apply(own, getattr(self.runner, 'aim_plan', None))
      self.aim_peak = max(self.aim_peak, abs(action.desiredCurvature - own))
      modelv2_send.modelV2.action = action
    else:
      self.aim.reset()
    self._status(drives)
    return action

  def _status(self, drives: bool) -> None:
    self.times.append(time.perf_counter() - getattr(self, "t_frame", time.perf_counter()))
    del self.times[:-200]
    for k, v in self.part_now.items():
      self.parts[k].append(v)
      del self.parts[k][:-200]
    now = time.monotonic()
    if now - self.status_t < STATUS_EVERY_S:
      return
    self.status_t = now
    parallax_mode.write_status({
      "t": parallax_mode._wall(), "head": self.head_name, "driving": bool(drives), "mic": self.mic,
      "side": self.side_strips is not None, "frames": self.frames, "drove": self.drove, "skipped": self.skipped,
      "frame_ms": spread(self.times),
      # in the frame: the inputs' upload and the run's start, the CPU work in the eGPU's wait (side strips, sound, the
      # head's forecast), the eGPU still busy after it (0 = the CPU work is the slower part), the head's finish
      "parts_ms": {k: spread(v)["p50"] for k, v in self.parts.items() if v},
      # aiming ahead: its seconds, and the most it added to the curve since the last status (1/m)
      "aim": self.aim.extra, "aim_max": round(self.aim_peak, 4),
      # of the last frames, the share (%) in which the side view's and the windows' nets had an answer; launches on the
      # eGPU a frame, and frames whose whole pictures had to go there
      **{k: round(100. * sum(v) / len(v)) for k, v in self.views.items() if v},
      "launches": 1 if self.launch is not None else 3, "whole_pictures": self.whole_pictures,
      # the two processes: running / loading / down, their starts, how often one stood still over 0.5 s and the longest
      "processes": {k: p.info() for k, p in self.processes.items() if p is not None},
    })
    self.aim_peak = 0.
