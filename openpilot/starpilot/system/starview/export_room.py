"""Room for Galaxy's replay exports on a comma its deleter keeps full (patch 123).

Upstream's export budget (starpilot/replay/export.py `disk_budget`) keeps max(5 GB, 10 % of the disk) free and lets an
export have half of what is above that. The comma's own deleter (system/loggerd/deleter.py) deletes the oldest drives
only once less than max(5 GB, 10 %) is free - the same line - so a comma that has filled up once sits right on it and
an export never had room. The owner's comma, Dec 23: 9.5 GB free of 94.5 GB, an export's room 6 MB, one segment needs
29 MB ("Not enough free recording storage"), Galaxy's Export segment refused every time.

Here the export keeps the deleter's own floor, 5 GB, free instead: on that comma ~2.2 GB of room. While an export
writes below the 10 % line the deleter deletes the oldest drives back to it, as new driving does - about the video's
size sooner than otherwise (~30 MB a segment). The drive being exported is leased (route_inventory.SourceLease: the
deletion paths cooperate with its locks), and the export stops if the 5 GB floor is ever reached (upstream's
`disk_budget(...) <= 0` checks, unchanged). Never more than upstream keeps: on a small disk it is upstream's 5 GB.
Hook: one line in export.py's disk_budget after upstream's reserve; owner.py and the render worker both call it.

Patch 124 (Dec 23, the owner's first export after 123: "Replay export failed: Not enough free storage to finalize
replay"): upstream's ExportVideo.finalize checks the 10 % line again on its own, inline (free - the video's bytes
under max(5 GB, 10 %): the copy ffmpeg makes while it packs the MP4 must fit above it), so the video rendered and
then failed at the end. `finalizing` lifts the free space it reads by the difference between that line and ours, so
upstream's own check compares against the 5 GB floor, its formula and message unchanged. Hook: one line in finalize
right after its disk_usage.
"""
import math

FLOOR = 5 * 1024 ** 3   # the deleter's MIN_BYTES


def reserve(usage, upstream: int) -> int:
  """The free space an export leaves: the deleter's floor, never more than upstream's own reserve."""
  return min(int(upstream), FLOOR)


def finalizing(usage):
  """The disk usage finalize reads, its free space lifted so its own max(5 GB, 10 %) line acts as our floor."""
  theirs = max(5 * 1024 ** 3, math.ceil(usage.total * .1))
  return usage._replace(free=usage.free + theirs - reserve(usage, theirs))
