"""Video recording back after the comma's video chip crashes mid-drive (patch 85, Dec 1).

Dec 1: two minutes into a drive the live-video encoder started (stream_encoderd: StarView turns it on for the tablet's
camera view and the Scene view's car detector), the recording encoder put out nothing more from that moment, and 18 s
later the kernel's video driver reported a SYS_ERROR (msm_vidc). Both encoderds kept running on dead sessions: no video
in the drive's files and no camera video on the tablet for the rest of the drive, until the owner went offroad and back
onroad - fresh encoders worked at once. Sep 24 the same, also as the live video started.

starviewd already sees the stall (video_health_tick: road camera frames, no narrowRoadEncodeData for 10 s). Then
`Recovery`:
  1. the live video goes off at once (IsLiveStreaming: the manager stops stream_encoderd and its dead sessions);
  2. at the first moment openpilot isn't steering (in Park, or the tablet's carControl says neither engaged nor
     steering nor on the pedals - Always On Lateral too, except at a stop with only AOL on (patch 88) -, without it
     IsEngaged and the AOL check; starting the encoders is a burst of encoder set-ups, the kind that made calibrationd
     miss its deadlines on 09-22/23; starviewd._steering_now), FLAG is held for
     HOLD_S: encoderd's should_run (`encoderd_run`, one hook in system/manager/process_config.py) is false, so the
     manager stops encoderd the normal way and starts it again after. A process stopped by its should_run is not
     "shouldBeRunning", so no "Process Not Running" alert (killing it instead would leave one for the whole drive: the
     manager never restarts a native process that died). loggerd takes a restarted encoderd's video into the segment
     it is on (its "older segment" branch: "this can happen if you restart encoderd");
  3. video back within WAIT_S -> recovered; the live video may start again after SETTLE_S of clean recording (the drive
     hold's own rule). A second crash in the same drive: recovered the same way, and the live video stays off until the
     car turns off (the recording comes first). No video after a restart: one more try, then "failed" (the tablet says
     to reboot when parked).
Car off resets everything. Standard library only: the manager imports encoderd_run.
"""
import os
import time

FLAG = "/dev/shm/starview_encoder_restart"
DRIVER_DOOR = "/dev/shm/starview_driver_door"   # card's doors and Park (car_doors.py): in Park nothing steers
FLAG_FRESH_S = 10.0     # a flag nobody removes (starviewd gone) stops holding encoderd off after this
HOLD_S = 3.0            # encoderd held off this long: the manager looks twice a second (SIGKILL after 5 s if it hangs)
WAIT_S = 20.0           # recording back within this after the restart, else try again
SETTLE_S = 30.0         # clean recording before the live video may start again
MAX_RESTARTS = 2        # per drive
LIVE_OFF_AFTER = 2      # crashes in one drive after which the live video stays off until the car turns off

OK, WAITING, RESTARTING, CHECKING, FAILED = "ok", "waiting", "restarting", "checking", "failed"


def encoderd_run(started, params, CP) -> bool:
  """encoderd's extra should_run condition: false while starviewd holds FLAG (fresh)."""
  try:
    age = time.time() - os.path.getmtime(FLAG)  # noqa: TID251  file mtimes are wall clock
    return not 0 <= age < FLAG_FRESH_S          # a clock set back can't hold encoderd off
  except OSError:
    return True


class Recovery:
  def __init__(self, flag: str = FLAG, log=print):
    self.flag = flag
    self.log = log
    self.state = OK
    self.t = 0.0                 # when the current state's wait started
    self.restarts = 0            # this drive
    self.crashes = 0             # this drive
    self.recovered_at = None     # monotonic, the last recovery
    self.live_off_drive = False

  def _hold(self, now: float):
    try:
      with open(self.flag, "w") as f:
        f.write("1\n")
    except OSError as e:
      self.log(f"starview: encoder restart: can't write {self.flag}: {e}")
      return
    self.state, self.t = RESTARTING, now
    self.restarts += 1
    self.log(f"starview: restarting the recording encoder (try {self.restarts})")

  def _release(self):
    try:
      os.remove(self.flag)
    except OSError:
      pass

  def _recovered(self, now: float, how: str):
    self.state, self.recovered_at = OK, now
    if self.crashes >= LIVE_OFF_AFTER:
      self.live_off_drive = True
    self.log(f"starview: video encoder output back ({how})" +
             ("; live video off until the car turns off" if self.live_off_drive else ""))

  def tick(self, now: float, onroad: bool, stalled: bool, steering) -> None:
    """Once a second. stalled: starviewd's video health says the recording encoder is silent (>= 10 s).
    steering: a callable, asked only when a restart is due (it may read a socket)."""
    if not onroad:
      if self.state == RESTARTING:
        self._release()
      if self.state != OK or self.crashes:
        self.log("starview: car off - encoder recovery reset")
      self.__init__(self.flag, self.log)
      return
    if self.state == RESTARTING:
      if now - self.t >= HOLD_S:
        self._release()
        self.state, self.t = CHECKING, now
      return
    if self.state == CHECKING:
      if not stalled:
        self._recovered(now, "after the restart")
      elif now - self.t >= WAIT_S:
        self.state = WAITING if self.restarts < MAX_RESTARTS else FAILED
        self.log("starview: recording encoder still silent after the restart" +
                 ("; reboot the comma when parked" if self.state == FAILED else ""))
      return
    if self.state == FAILED:
      return
    if self.state == OK:
      if not stalled:
        return
      self.state, self.t = WAITING, now
      self.crashes += 1
      self.log("starview: recording encoder stalled - live video off, restart when openpilot isn't steering")
    # WAITING
    if not stalled:
      self._recovered(now, "by itself")
      return
    if steering():
      return
    self._hold(now)

  def live_ok(self, now: float) -> bool:
    """May the live video (stream_encoderd) run?"""
    if self.state != OK or self.live_off_drive:
      return False
    return self.recovered_at is None or now - self.recovered_at >= SETTLE_S

  def report(self) -> str:
    """For the tablet: "" all well, else waiting / restarting / failed / live_off."""
    if self.state in (RESTARTING, CHECKING):
      return RESTARTING
    if self.state != OK:
      return self.state
    return "live_off" if self.live_off_drive else ""
