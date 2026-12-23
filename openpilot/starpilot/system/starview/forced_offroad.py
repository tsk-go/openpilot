"""Galaxy's drive replays and replay exports with Force Offroad, not only with the car turned off (patch 122).

Upstream's replay owner (starpilot/replay/owner.py, LiveAuthority) lets a replay or an export run only when the comma is
offroad AND the car's ignition is off (parked_evidence.fresh_parked: "Turn off the vehicle before replaying a drive").
Galaxy's parked-only settings already take Force Offroad with the ignition on as parked (fresh_offroad), and the owner
asked for the same here (Dec 23: "Why do I totally need to shut off the car why it's going off-road not enough").

`Authority` wraps upstream's: upstream's answer first; when that is no, the same checks again with fresh_offroad instead
of fresh_parked - but only while Galaxy's Force drive state is "Offroad" (a deliberate choice, not a moment of Auto
between ignition and onroad). Everything else stays upstream's: no shutdown / reboot / uninstall pending, every panda
in noOutput with controls not allowed, not engaged, fresh deviceState saying not started, the manager offroad. The
owner keeps asking the authority while a replay or an export runs, so leaving Force Offroad stops it as upstream stops
it when the car turns on.

`_allowed_offroad` is upstream's LiveAuthority.allowed line for line with fresh_parked -> fresh_offroad
(test_forced_offroad re-derives it from upstream's source: if that test fails after a sync, copy upstream's again).
Hook: starpilot/replay/owner.py main(), right after `authority = LiveAuthority(params)`.
"""
import time


def forced_offroad(params) -> bool:
  """Galaxy's Force drive state is Offroad (the manager's request record, starpilot/drive_state)."""
  try:
    from openpilot.starpilot.drive_state.owner import DriveStateOwner
    from openpilot.starpilot.drive_state.resolver import Mode
    from openpilot.starpilot.storage import starpilot_storage_root
    st = DriveStateOwner(params, starpilot_storage_root() / "drive-state").snapshot()
    return bool(st.available and st.mode == Mode.OFFROAD)
  except Exception:
    return False


def _allowed_offroad(self):
  from openpilot.starpilot.parked_evidence import ParkedEvidence, fresh_offroad
  from openpilot.starpilot.saved_source import read_saved
  try:
    sm = self.evidence.snapshot()
    if sm is None:
      return False
    offroad, readable = read_saved(self.params, 'IsOffroad', 8)
    engaged, engaged_readable = read_saved(self.params, 'IsEngaged', 8)
    for key in ('DoShutdown', 'DoReboot', 'DoUninstall'):
      value, valid = read_saved(self.params, key, 8)
      if not valid or value not in (None, b'0'):
        return False
    pandas = sm['pandaStates']
    if (not pandas or any(str(p.pandaType) == 'unknown' or str(p.safetyModel) != 'noOutput' or p.controlsAllowed for p in pandas) or
        not engaged_readable or engaged not in (None, b'0')):
      return False
    evidence = ParkedEvidence(
      readable and offroad == b'1', sm.seen['deviceState'], sm.alive['deviceState'], sm.valid['deviceState'],
      bool(sm['deviceState'].started), int(sm.logMonoTime['deviceState']), int(sm.recv_time['deviceState'] * 1e9),
      sm.device_offset_ns, sm.after_mono_ns, sm.seen['pandaStates'], sm.alive['pandaStates'], sm.valid['pandaStates'],
      int(sm.logMonoTime['pandaStates']), int(sm.recv_time['pandaStates'] * 1e9),
      tuple(bool(p.ignitionLine or p.ignitionCan) for p in pandas),
    )
    return fresh_offroad(evidence, now_mono_ns=time.monotonic_ns(),
                         now_boot_ns=time.clock_gettime_ns(time.CLOCK_BOOTTIME))
  except (OSError, RuntimeError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
    return False


class Authority:
  """Upstream's LiveAuthority, and with Force Offroad on, the same checks without the ignition."""

  def __init__(self, inner, params, mode=forced_offroad):
    self.inner, self.params, self.mode = inner, params, mode
    self.evidence = inner.evidence

  def allowed(self):
    if self.inner.allowed():
      return True
    return bool(self.mode(self.params) and _allowed_offroad(self))

  def close(self):
    self.inner.close()
