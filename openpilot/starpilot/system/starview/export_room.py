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
"""

FLOOR = 5 * 1024 ** 3   # the deleter's MIN_BYTES


def reserve(usage, upstream: int) -> int:
  """The free space an export leaves: the deleter's floor, never more than upstream's own reserve."""
  return min(int(upstream), FLOOR)
