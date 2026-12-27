"""The side view and window processes on a busy comma (fork history 69, patch 130): one that stands still goes on where it
was, a start that failed is tried again. The processes are real where it matters (comma's frameworker with a small
encoder), the nets aren't."""
import time
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.selfdrive.modeld.parallax.vision import frameworker, sidenet
from openpilot.starpilot.system.starview import parallax_views as views

ENCODER = '''
import time
import numpy as np
class Sleepy:
  def __init__(self, path, sha256, shape):
    self.runs = 0
  def run(self, job):
    self.runs += 1
    wait = job.view(np.float64)[0]
    if wait < 0:
      raise RuntimeError("broken")
    time.sleep(wait)
    out = np.zeros({size}, np.float32)
    out[0] = 1.
    return out
'''


@pytest.fixture(autouse=True)
def commas_times(monkeypatch):
  """comma's own tests run with comma's times: put back what a process of ours sets."""
  for module, name in ((frameworker, "LOAD_TIMEOUT"), (frameworker, "HUNG_TIMEOUT"), (sidenet, "RESTARTS")):
    monkeypatch.setattr(module, name, getattr(module, name))


@pytest.fixture
def side(tmp_path, monkeypatch):
  size = 1 + sidenet.answer_size(sidenet.side_weights(sidenet.v4.weights())) + sidenet.LOOKS * sidenet.edge.C
  (tmp_path / "sleepy_encoder.py").write_text(ENCODER.replace("{size}", str(size)))
  monkeypatch.syspath_prepend(str(tmp_path))
  p = views.SideProcess(net="sleepy_encoder:Sleepy", env={})
  p.thread.join(30.)
  assert p.worker is not None
  yield p
  p.close()


def job(wait):
  x = np.zeros(14, np.float64)
  x[0] = wait
  return x.view(np.uint8)


def drive(p, seconds, frame, wait=0., first_wait=None):
  """modeld's frames, 20 a second: collect, free, enqueue. Returns the frames answered and the next frame."""
  answered, end = [], time.monotonic() + seconds
  while time.monotonic() < end:
    t = time.monotonic()
    got = p.collect()
    if got is not None:
      answered.append(got[0])
    if p.free():
      p.enqueue(job(wait if first_wait is None else first_wait), frame)
      first_wait = None
    assert time.monotonic() - t < .04          # modeld never waits for it
    frame += 1
    time.sleep(.05)
  return answered, frame


def test_standing_still_goes_on_where_it_was(side):
  answered, n = drive(side, .5, 0)
  assert answered
  pid = side.worker.pid
  answered, n = drive(side, 2.2, n, first_wait=1.2)       # over comma's 0.5 s: comma stops it, and needs a minute to load it again
  assert side.worker.pid == pid and answered[-1] > n - 5
  info = side.info()
  assert info["state"] == "running" and info["starts"] == 1 and info["stills"] == 1 and 1. < info["longest_s"] < 1.6


def test_a_hung_one_is_still_stopped_and_started_again(side, monkeypatch):
  monkeypatch.setattr(frameworker, "HUNG_TIMEOUT", .8)
  _, n = drive(side, .3, 0)
  pid = side.worker.pid
  drive(side, 1.3, n, first_wait=60.)
  side.thread.join(30.)
  assert side.worker is not None and side.worker.pid != pid and side.info()["starts"] == 2


def test_one_that_dies_is_started_again(side):
  _, n = drive(side, .3, 0)
  pid = side.worker.pid
  drive(side, .5, n, first_wait=-1.)
  side.thread.join(30.)
  assert side.worker is not None and side.worker.pid != pid and side.info()["starts"] == 2


class FakeWorker:
  pid = 1

  def __init__(self):
    self.busy = []

  def free(self):
    return True

  def close(self):
    pass


def failing(monkeypatch, failures):
  made = []

  def worker(*args):
    made.append(1)
    if len(made) <= failures:
      raise frameworker.FrameWorkerError('frame process did not load')
    return FakeWorker()
  monkeypatch.setattr(sidenet, "FrameWorker", worker)
  clock = SimpleNamespace(t=1000.)
  monkeypatch.setattr(views, "time", SimpleNamespace(monotonic=lambda: clock.t))
  return made, clock


def settle(p):
  p.thread.join(5.)
  return p.free()


def test_a_start_that_failed_is_tried_again(monkeypatch):
  made, clock = failing(monkeypatch, 2)
  p = views.CabinProcess()
  assert not settle(p) and p.info()["state"] == "down"
  clock.t += views.RETRY_S - 1
  assert not settle(p) and len(made) == 1                  # not at once: loading is heavy
  clock.t += 2
  p.free()
  assert not settle(p) and len(made) == 2
  clock.t += views.RETRY_S + 1
  p.free()
  assert settle(p) and len(made) == 3
  assert p.info() == {"state": "running", "starts": 3, "stills": 0, "longest_s": 0.}


def test_it_gives_up_after_so_many_starts(monkeypatch):
  made, clock = failing(monkeypatch, 100)
  p = views.SideProcess()
  for _ in range(20):
    settle(p)
    clock.t += views.RETRY_S + 1
  assert len(made) == views.STARTS and p.info()["state"] == "down" and p.info()["starts"] == views.STARTS


def test_after_running_well_the_starts_are_forgotten(monkeypatch):
  made, clock = failing(monkeypatch, 0)
  p = views.SideProcess()
  for _ in range(3):
    assert settle(p)
    p.failed("died")                    # three deaths, each a while apart
  assert settle(p) and p.starts == 4
  clock.t += views.GOOD_S + 1
  assert settle(p) and p.starts == 1
  p.failed("died")
  assert settle(p) and len(made) == 5


def test_modeld_going_starts_nothing_again(monkeypatch):
  made, clock = failing(monkeypatch, 1)
  p = views.SideProcess()
  settle(p)
  p.close()
  clock.t += 1000.
  settle(p)
  clock.t += 1000.
  settle(p)
  assert len(made) == 1


def test_commas_package_takes_our_times(monkeypatch):
  """comma's code reads the three when it needs them, so setting them from outside works. If this fails after a new
  Parallax version, look how his processes are started and stopped now."""
  failing(monkeypatch, 0)
  assert (frameworker.LOAD_TIMEOUT, frameworker.HUNG_TIMEOUT, sidenet.RESTARTS) == (60., .5, 1)
  settle(views.SideProcess())
  assert (frameworker.LOAD_TIMEOUT, frameworker.HUNG_TIMEOUT, sidenet.RESTARTS) == (180., 5., 3)
  worker, side = (open(m.__file__).read() for m in (frameworker, sidenet))
  assert "ready = self._answer(LOAD_TIMEOUT)" in worker
  assert "time.monotonic() - self.busy[0][2] > HUNG_TIMEOUT" in worker
  assert "if self.starts > RESTARTS:" in side and "self.worker = FrameWorker(*self.args)" in side


def test_the_real_nets_load_in_our_leaner_processes():
  """comma's nets made by our classes in processes of their own, on this box's CPU."""
  env = {"DEV": "CPU", "JIT_BATCH_SIZE": "0"}
  processes = views.SideProcess(env=env), views.CabinProcess(env=env)
  try:
    assert [p.args[2] for p in processes] == [views.MODULE + ":SideViews", views.MODULE + ":CabinViews"]
    for p in processes:
      p.thread.join(120.)
      assert p.worker is not None and p.free()
  finally:
    for p in processes:
      p.close()


def test_the_leaner_nets_are_commas(monkeypatch):
  calls = []
  monkeypatch.setattr(views, "lean", lambda: calls.append("lean"))
  for ours, commas in ((views.SideViews, sidenet.SideViews), (views.CabinViews, sidenet.CabinViews)):
    monkeypatch.setattr(commas, "__init__", lambda self, *args: calls.append(args))
    ours("path", "sha", (1,))
    assert issubclass(ours, commas) and "run" not in vars(ours)
  assert calls == [("path", "sha", (1,)), "lean"] * 2


def test_memory_nearly_full_stops_the_windows_then_the_side_view(monkeypatch):
  made, clock = failing(monkeypatch, 0)
  side, cabin = views.SideProcess(), views.CabinProcess()
  assert settle(side) and settle(cabin)
  room = views.Room((cabin, side))

  def second(percent):
    clock.t += 1.
    room.update(percent)
    settle(cabin)
    settle(side)
    return [p.info()["state"] == "running" for p in (side, cabin)]
  for _ in range(20):
    assert second(87) == [True, True]
  assert second(89) == second(89) == second(89) == [True, True]      # not for a short peak
  second(80)
  assert second(89) == second(89) == second(89) == [True, True]
  assert second(89) == [True, False]
  assert "memory" in cabin.info()["state"] and cabin.info()["starts"] == 1
  for _ in range(9):
    assert second(89) == [True, False]                               # the memory of the first one comes back first
  assert second(89) == [False, False]
  for _ in range(100):
    assert second(70) == [False, False]                              # for the rest of the drive
  assert len(made) == 2
  second(95)


def test_one_that_is_told_to_stop_while_it_loads_stops_once_loaded(monkeypatch):
  import threading
  gate = threading.Event()
  closed = []

  class Slow(FakeWorker):
    def __init__(self, *args):
      gate.wait(5.)
      super().__init__()

    def close(self):
      closed.append(1)
  monkeypatch.setattr(sidenet, "FrameWorker", Slow)
  p = views.CabinProcess()
  p.stop("off, memory nearly full")
  assert not p.free()
  gate.set()
  assert not settle(p)
  assert not settle(p) and p.worker is None and closed == [1]


def test_openpilots_own_limit():
  """selfdrived's Low Memory; ours has to come before it."""
  from pathlib import Path
  text = (Path(views.__file__).resolve().parents[3] / "selfdrive/selfdrived/selfdrived.py").read_text()
  assert "self.sm['deviceState'].memoryUsagePercent > 90" in text and views.FULL_PERCENT < 90
