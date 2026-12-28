"""The comma's drive logs for StarView's bookmarks (patch 113, Dec 17; owner: "the same zip file as we had till now for
each bookmark but that folder should also contain the logs", "the less clicking I have to do the better").

StarView's bookmark export asks (starviewd action `bookmark_logs` {times: [unix ms]}) which one-minute log pieces
cover each bookmark - from BEFORE_S before it (a bookmark is pressed after what it is about) to AFTER_S after - and
downloads them through the files API (/fs/get) into that bookmark's folder in the zip. loggerd closes a segment's
log when its minute ends, so the file's time is the segment's end (as replay.list_drives takes it). The full log
(rlog) when the comma still has it, else the small one (qlog).

`short` (patch 134; StarView 3.1.0): those of the times whose bookmark the tablet made by itself as the driver took the
wheel - not after the fact, and many in a drive - so from SHORT_BEFORE_S before it.

Only with the car off (starviewd refuses while openpilot is started): the download goes over the USB hub the eGPU
shares, and a copy over it while driving made the big model fall back once (fork history 28). Standard library only."""
import os

ROOT = "/data/media/0/realdata"
SEGMENT_S = 60.0
BEFORE_S = 90.0
SHORT_BEFORE_S = 20.0
AFTER_S = 15.0
MAX_TIMES = 100
LOG_NAMES = ("rlog.zst", "rlog.bz2", "rlog", "qlog.zst", "qlog.bz2", "qlog")


def segments(root: str = ROOT) -> list[tuple[float, str, str, int]]:
  """[(end in unix s, segment folder, log path, size)] for every segment folder that has a log."""
  out = []
  try:
    entries = list(os.scandir(root))
  except OSError:
    return out
  for e in entries:
    try:
      if "--" not in e.name or not e.is_dir():
        continue
    except OSError:
      continue
    for name in LOG_NAMES:
      path = os.path.join(e.path, name)
      try:
        st = os.stat(path)
      except OSError:
        continue
      out.append((st.st_mtime, e.name, path, st.st_size))
      break
  return out


def around(segs, t_s: float, before_s: float = BEFORE_S) -> list[dict]:
  """The pieces covering before_s before t_s to AFTER_S after it, oldest first."""
  picked = sorted(s for s in segs if t_s - before_s < s[0] and s[0] - SEGMENT_S < t_s + AFTER_S)
  return [{"name": f"{folder}--{os.path.basename(path)}", "path": path, "size": size} for _end, folder, path, size in picked]


def find(times, root: str = ROOT, short=None) -> dict:
  """starviewd's action: {"ok", "logs": {"<unix ms>": [{name, path, size}]}}."""
  if not isinstance(times, list) or not times:
    return {"ok": False, "error": "times: a list of unix ms"}
  try:
    ms = [int(t) for t in times[:MAX_TIMES]]
    brief = {int(t) for t in short} if isinstance(short, list) else set()
  except (TypeError, ValueError):
    return {"ok": False, "error": "times: a list of unix ms"}
  segs = segments(root)
  return {"ok": True, "logs": {str(t): around(segs, t / 1000.0, SHORT_BEFORE_S if t in brief else BEFORE_S) for t in ms}}
