"""Parallax's side view and window networks kept running on a busy comma (fork history 69, patch 130). comma's
vision/sidenet.py runs each in a process of its own on the small cores (0 - 3) and stops one that hasn't answered for
0.5 s, starts it again once, and gives that start 60 s. On the owner's comma those cores are 65 - 85 % busy before
Parallax (card, locationd, starviewd, loggerd ...): Dec 27, two minutes into a drive, both stood still for over half a
second at the same moment, were stopped, didn't load again within the 60 s, and the rest of the drive had neither
(Parallax drove on without them, as it can).

Here, comma's processes with more patience, comma's package unchanged:
- a process that stands still is only stopped after HUNG_S. Until then its frames go without that view (both its slots
  are busy, nothing is sent, modeld never waits), and it goes on where it was;
- a start may take LOAD_S;
- one that died or didn't load is started again RETRY_S later, at most STARTS times without GOOD_S of running between.
Standing still over STILL_S is counted and logged when it ends, and the status says how each one is doing (info()).

And smaller (patch 131): openpilot won't engage over 90 % memory used (Low Memory), and with both processes the owner's
comma got there. After it has made its graph each one gives back what only the making needed (lean(): on this box 50 of its
120 MB), and modeld does the same after its warm-up. And if memory still gets to FULL_PERCENT, the windows' process is
stopped for the rest of the drive, then the side view's (Room): Parallax drives without them, openpilot doesn't engage
without memory."""
import ctypes
import gc
import time

from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.modeld.parallax.vision import frameworker, sidenet

MODULE = 'openpilot.starpilot.system.starview.parallax_views'
LOAD_S = 180.       # comma: 60
HUNG_S = 5.         # comma: 0.5
STILL_S = .5        # longer without an answer counts as standing still
STARTS = 4          # comma: 2
RETRY_S = 20.       # comma never tries a failed start again
GOOD_S = 300.       # running this long, the starts before are forgotten
FULL_PERCENT = 88   # deviceState's memory used; openpilot: over 90 = Low Memory
FULL_S = 3.         # for this long
NEXT_S = 10.        # after stopping one, before the next: the memory comes back in a moment


def lean() -> None:
  """Give the memory that was only needed to get ready back to the system: Python keeps it otherwise."""
  gc.collect()
  try:
    ctypes.CDLL("libc.so.6").malloc_trim(0)
  except (OSError, AttributeError):
    pass


class SideViews(sidenet.SideViews):
  """comma's, in its process"""
  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    sidenet.v4.weights.cache_clear()      # the nets have their own copies now
    lean()


class CabinViews(sidenet.CabinViews):
  """comma's, in its process"""
  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    sidenet.v4.weights.cache_clear()
    lean()


class Patient:
  """Before sidenet's SideProcess / CabinProcess. modeld's frame calls collect(), then free(), then enqueue() when free."""
  up_since: float | None = None
  down_since: float | None = None
  still_since: float | None = None
  stills = 0
  longest = 0.
  begun = 0
  off = ""

  def begin(self, *args):
    # comma's code reads these three each time it needs them
    frameworker.LOAD_TIMEOUT, frameworker.HUNG_TIMEOUT, sidenet.RESTARTS = LOAD_S, HUNG_S, STARTS - 1
    super().begin(*args)

  def start(self, old):
    self.begun += 1
    self.up_since = self.down_since = self.still_since = None
    super().start(old)

  def free(self):
    now = time.monotonic()
    worker = self.worker
    if self.off:
      if worker is not None:      # it was still loading when it was told to stop
        self.stop(self.off)
      return False
    if worker is None:
      self._again(now)
      return False
    if self.up_since is None:
      self.up_since = now
    elif now - self.up_since > GOOD_S and self.starts > 1:
      self.starts = 1
    self._watch(worker, now)
    return super().free()

  def stop(self, why):
    """For the rest of the drive. The process ends in a thread, modeld doesn't wait for it."""
    self.off = why
    old, self.worker = self.worker, None
    if old is not None:
      self.starts = STARTS        # so that the thread only closes the old one
      super().start(old)

  def _again(self, now):
    """No process: it is loading (its thread runs), or the start failed and is due again."""
    if self.thread.is_alive():
      return
    if self.down_since is None:
      self.down_since = now
    elif now - self.down_since >= RETRY_S and self.starts < STARTS:
      cloudlog.warning(f'{self.name}: started again ({self.starts + 1} of {STARTS})')
      self.start(None)

  def _watch(self, worker, now):
    waiting = now - worker.busy[0][2] if worker.busy else 0.
    if waiting > STILL_S:
      if self.still_since is None:
        self.still_since = worker.busy[0][2]
        self.stills += 1
      self.longest = max(self.longest, now - self.still_since)
    elif self.still_since is not None:
      cloudlog.warning(f'{self.name}: stood still for {now - self.still_since:.1f} s, goes on')
      self.still_since = None

  def info(self) -> dict:
    """For the status: running / loading / down / why it was stopped, how often it was started, how often it stood still and the longest (s)"""
    state = self.off or ("running" if self.worker is not None else "loading" if self.thread.is_alive() else "down")
    return {"state": state, "starts": self.begun, "stills": self.stills, "longest_s": round(self.longest, 1)}


class SideProcess(Patient, sidenet.SideProcess):
  def __init__(self, net=MODULE + ':SideViews', **kwargs):
    super().__init__(net, **kwargs)


class CabinProcess(Patient, sidenet.CabinProcess):
  def __init__(self, net=MODULE + ':CabinViews', **kwargs):
    super().__init__(net, **kwargs)


class Room:
  """Stops the windows' process, then the side view's, while the comma's memory is nearly full."""
  def __init__(self, processes):
    self.left = [p for p in processes if p is not None]      # the first one goes first
    self.full_since: float | None = None
    self.stopped_at: float | None = None

  def update(self, percent) -> None:
    if not self.left:
      return
    now = time.monotonic()
    if percent < FULL_PERCENT:
      self.full_since = None
      return
    if self.full_since is None:
      self.full_since = now
    if now - self.full_since < FULL_S or (self.stopped_at is not None and now - self.stopped_at < NEXT_S):
      return
    process, self.stopped_at = self.left.pop(0), now
    cloudlog.warning(f'{process.name}: stopped for this drive, memory {percent} % used')
    process.stop("off, memory nearly full")
