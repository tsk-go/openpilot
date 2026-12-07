"""StarView's live video kept on against webrtcd's start-up teardown (patch 90, Dec 7).

StarView's tablet video (the camera view, and the Scene view's car detector) comes from the comma's live encoder:
starviewd sets IsLiveStreaming and reads livestream*EncodeData itself - no WebRTC. The manager starts webrtcd on the
same param (process_config: `or_(livestream, notcar)`), and since upstream's Dec 6 `12cd7385a9` ("webrtcd: tear down a
livestream nobody asked for", #39526) webrtcd clears IsLiveStreaming 30 s after it starts when no WebRTC stream
connected. With the tablet that is always: its live video would stop 30 s after it started, starviewd would ask for it
again a second later (openpilot_tick), webrtcd would start again - the encoder stopped and restarted every ~30 s.

So starviewd keeps HOLD fresh (once a second, from its own 1 s thread) while it wants the live video, and webrtcd's
teardown (one hook, `schedule_teardown`'s clear) leaves IsLiveStreaming alone while the hold is fresh. A hold older
than FRESH_S (starviewd stopped or crashed) counts as none, so webrtcd behaves as upstream's again. Standard library
only: webrtcd imports it.
"""
import os
import time

HOLD = "/dev/shm/starview_live_hold"
FRESH_S = 5.0


def mark(on: bool, path: str = HOLD, now: float | None = None) -> None:
  """starviewd, every second: on = StarView has IsLiveStreaming set for the tablet. The file holds the monotonic
  time (one clock for every process on the comma; the wall clock jumps when offline mode sets it)."""
  try:
    if on:
      with open(path, "w") as f:
        f.write(f"{time.monotonic() if now is None else now:.3f}")
    elif os.path.exists(path):
      os.remove(path)
  except OSError:
    pass


def held(path: str = HOLD, now: float | None = None) -> bool:
  """webrtcd's teardown: True while StarView's live video is on (the hold renewed within FRESH_S)."""
  try:
    with open(path) as f:
      age = (time.monotonic() if now is None else now) - float(f.read())
  except (OSError, ValueError):
    return False
  return -1.0 <= age <= FRESH_S
