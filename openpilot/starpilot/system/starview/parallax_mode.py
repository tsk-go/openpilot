"""comma's Parallax on this fork's parallax branch (fork history 69). Parallax is Shane Smiskol's experiment on comma's
parallax branch (commaai/openpilot; parallax-v3 before Dec 26): a small network on top of comma's Big model (the eGPU)
that reads Big's own vision, the recent past, the blinker and blind-spot lights, a side view from the wide camera, the
car's windows in the driver camera and the microphone, and steers and sets gas / brake itself. Its package is comma's,
copied unchanged into selfdrive/modeld/parallax/ (without its Reality View and the tests that need comma's own modeld, UI,
schema or Tesla). This file is ours: the switch, comma's model files, the choice modeld makes as it starts, its status,
and Galaxy's rows. parallax_model.py runs it (it imports tinygrad).

Only on comma's own tinygrad: comma's model file (Big with Parallax's taps) was built with tinygrad 9ae5c0bd, which is
this repo's tinygrad_repo; StarPilot's own models run on the pinned runtime in tinygrad_model_runtime/ (another build),
and one process can only have one. So the choice is made as modeld is imported, before tinygrad (ON): with Parallax,
modeld skips the pinned runtime and loads no small model. If Parallax can't start, or the eGPU fails while driving,
modeld exits with the fallback code and the manager starts it again on the small model for the rest of the drive
(STARPILOT_MODELD_RECOVERY_SMALL_ONLY, where Parallax is never chosen); the next drive tries Parallax again. A start
that ended without a word (modeld died while starting) turns Parallax off until it is chosen again in Galaxy.

Hooks (each marked # fork): modeld.py - the import and the pinned runtime's line, startup() after CHESTNUT, the load in
load_big, no small model after it, lost() in the eGPU failure's except, frame() before the run, drive() after the
modelV2 message is filled; feature_settings_owner.py - rows and apply. turn_curve / turn_hold / turn_finish and Low
Speed Smoothing step aside while Parallax runs (they reshape the stock model's steering)."""
import hashlib
import json
import os
import shutil
import signal
import sys
import time
import urllib.request

KEY = "starview:parallax"
MIC_KEY = "starview:parallax_mic"
SIDE_KEY = "starview:parallax_side"
CABIN_KEY = "starview:parallax_cabin"
AIM_KEY = "starview:parallax_aim"
AIM_LABEL = "Parallax aims ahead"
AIM_REASON = ("Parallax was trained on a Model Y to ask for where the wheel should be 0.25 s later; the Sienna's " +
              "steering follows 0.35 - 0.5 s behind, so it turns in late, then runs past. This adds the next bit of " +
              "Parallax's own planned path, so turning in and unwinding both start that much sooner. Off: comma's " +
              "curve as it is. Try 0.2 s. From the next start.")
SIDE_LABEL = "Parallax uses the side camera view"
SIDE_REASON = ("One strip across the wide camera, 58 degrees to each side, read by a small network of its own on the comma's " +
               "graphics chip, in a process of its own. Off: Parallax runs without it, as it does when an answer is late.")
CABIN_LABEL = "Parallax looks out of the side windows"
CABIN_REASON = ("The windows of the van in the driver camera (both front, both rear, the rear window), for cars beside and " +
                "behind. Only the glass is cut out, nothing is recorded or sent, and comma trained it so it can't learn from the " +
                "driver. Off: Parallax runs without it.")
LABEL = "Parallax (comma experiment)"
MIC_LABEL = "Parallax hears the microphone"
CHOICES = ("Off", "V3", "V4")
AIM_CHOICES = {"Off": 0., "0.1 s": .1, "0.2 s": .2, "0.3 s": .3}   # seconds further than comma's (parallax_aim)
HEADS = {"Off": "off", "V3": "v3", "V4": "v4"}

SETTINGS = "/data/starview/parallax.json"            # {"head": off / v3 / v4, "mic", "side", "cabin": bool, "aim": s}
STATE = "/data/starview/parallax_state.json"         # starting / loaded / failed (until chosen again) / last fallback
STATUS = "/dev/shm/starview_parallax.json"           # live, from modeld, about once a second
DIR = "/data/starview/parallax"
SMALL_ONLY_ENV = "STARPILOT_MODELD_RECOVERY_SMALL_ONLY"
EGPU_WAIT_S = 10.

# comma's files at the commit they were first taken from (f57e258, Dec 20: V4.1.1); the same in every version since, V4.3.1 too.
# Git LFS on GitHub, served by media.githubusercontent.com (offline mode lets GitHub's ranges through).
COMMIT = "f57e2588994f84bcca8fd7973bc8da0addf43ee4"
GRAPH = "big_driving_parallax_tinygrad.pkl"
FILES = {
  GRAPH: ("878e30aee913f0a35290feb86d0073cb3fd31aee6df7f92b7d68837baeec82cb", 766865004),
  "big_driving_warp_1344x760_tinygrad.pkl": ("03e239d1ab9775c3e329a181199b0f9e5b0e905c0e891c67e86722827308c879", 463324),
  "big_driving_warp_1928x1208_tinygrad.pkl": ("1e8b4e7be07b2b3040a33c0abdd9798b55514ee9bae2069c9babdec506cdd360", 463325),
}
URL = "https://media.githubusercontent.com/media/commaai/openpilot/" + COMMIT + "/openpilot/selfdrive/modeld/models/{name}"
STAMP = "verified.json"                              # in DIR: {name: [size, mtime_ns, sha256]} once checked

REASON = ("comma's experiment (Shane Smiskol's Parallax, comma's parallax branch): a network on comma's Big model that " +
          "steers and sets gas / brake itself. Trained on one driver's Model Y, so expect it to drive differently here; " +
          "keep your hands ready. Needs the eGPU and comma's model files (767 MB). Change it parked; from the next start. " +
          "If it can't start, or the eGPU fails, the drive goes on with the normal model.")
MIC_REASON = ("Parallax also listens to the last 1.6 s of sound (rough loudness in 64 pitch bands, nothing recorded or " +
              "sent; openpilot's own alert sounds are left out). Off: it runs as a head without sound would.")


# --- files ---

def _wall() -> float:
  return time.time()  # noqa: TID251  wall clock: times shown to the owner, kept across reboots


def _read_json(path, default):
  try:
    with open(path) as f:
      value = json.load(f)
    return value if isinstance(value, dict) else default
  except (OSError, ValueError):
    return default


def _write_json(path, value):
  os.makedirs(os.path.dirname(path), exist_ok=True)
  tmp = path + ".tmp"
  with open(tmp, "w") as f:
    json.dump(value, f)
  os.replace(tmp, path)


def settings(path=None) -> dict:
  raw = _read_json(path or SETTINGS, {})
  head = raw.get("head", "off")
  aim = raw.get("aim", 0.)
  return {"head": head if head in ("off", "v3", "v4") else "off", "mic": raw.get("mic", True) is not False,
          "side": raw.get("side", True) is not False, "cabin": raw.get("cabin", True) is not False,
          "aim": aim if aim in AIM_CHOICES.values() else 0.}


def save_settings(head=None, mic=None, side=None, path=None, aim=None, cabin=None) -> dict:
  current = settings(path)
  if head is not None:
    current["head"] = head
  if mic is not None:
    current["mic"] = bool(mic)
  if side is not None:
    current["side"] = bool(side)
  if cabin is not None:
    current["cabin"] = bool(cabin)
  if aim is not None:
    if aim not in AIM_CHOICES.values():
      raise ValueError("aim")
    current["aim"] = aim
  _write_json(path or SETTINGS, current)
  return current


def state(path=None) -> dict:
  return _read_json(path or STATE, {})


def _update_state(change, path=None):
  try:
    value = state(path)
    change(value)
    _write_json(path or STATE, value)
  except OSError:
    pass


def file_path(name, root=None):
  return os.path.join(root or DIR, name)


def files_ready(root=None) -> bool:
  """Every file there at its size and checked against its SHA-256 since it last changed."""
  stamp = _read_json(os.path.join(root or DIR, STAMP), {})
  for name, (sha, size) in FILES.items():
    try:
      st = os.stat(file_path(name, root))
    except OSError:
      return False
    if st.st_size != size or stamp.get(name) != [size, st.st_mtime_ns, sha]:
      return False
  return True


def _sha256(path) -> str:
  with open(path, "rb") as f:
    return hashlib.file_digest(f, "sha256").hexdigest()


def download(root=None, opener=None, out=print) -> bool:
  """comma's three files into DIR, each resumed where a cut-off download stopped and checked against its SHA-256."""
  root = root or DIR
  opener = opener or urllib.request.urlopen
  os.makedirs(root, exist_ok=True)
  stamp_path = os.path.join(root, STAMP)
  stamp = _read_json(stamp_path, {})
  missing = sum(size for name, (_sha, size) in FILES.items() if not os.path.exists(file_path(name, root)))
  if shutil.disk_usage(root).free < missing + (500 << 20):
    out(f"not enough free space in {root}: {missing >> 20} MB to download, and 500 MB kept free")
    return False
  ok = True
  for name, (sha, size) in FILES.items():
    final = file_path(name, root)
    try:
      st = os.stat(final)
      if st.st_size == size and stamp.get(name) == [size, st.st_mtime_ns, sha]:
        out(f"{name}: already here")
        continue
      if st.st_size == size and _sha256(final) == sha:
        stamp[name] = [size, os.stat(final).st_mtime_ns, sha]
        _write_json(stamp_path, stamp)
        out(f"{name}: already here")
        continue
    except OSError:
      pass
    part = final + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if have > size:
      os.unlink(part)
      have = 0
    if have < size:
      request = urllib.request.Request(URL.format(name=name), headers={"Range": f"bytes={have}-"} if have else {})
      try:
        with opener(request, timeout=30) as response:
          if have and getattr(response, "status", 206) != 206:
            have = 0                      # the server sent the whole file: start over
          with open(part, "ab" if have else "wb") as f:
            shown = -1
            while True:
              chunk = response.read(1 << 20)
              if not chunk:
                break
              f.write(chunk)
              have += len(chunk)
              percent = have * 100 // size
              if percent // 5 != shown and size > 10 << 20:
                shown = percent // 5
                out(f"{name}: {percent} % ({have >> 20} of {size >> 20} MB)")
      except OSError as e:
        out(f"{name}: download stopped ({e}); run it again to go on from {have >> 20} MB")
        ok = False
        continue
    if os.path.getsize(part) != size or _sha256(part) != sha:
      os.unlink(part)
      out(f"{name}: wrong file (size or SHA-256), removed; run it again")
      ok = False
      continue
    os.replace(part, final)
    stamp[name] = [size, os.stat(final).st_mtime_ns, sha]
    _write_json(stamp_path, stamp)
    out(f"{name}: ready")
  return ok and files_ready(root)


# --- the choice modeld makes as it is imported ---

def _egpu_present() -> bool:
  try:
    from openpilot.common.hardware.usb import CHESTNUT_USB_PRODUCT, USB_DEVICES_PATH, is_chestnut_usb_id
    for d in USB_DEVICES_PATH.glob("*"):
      try:
        usb_id = (int((d / "idVendor").read_text(), 16), int((d / "idProduct").read_text(), 16))
        if is_chestnut_usb_id(*usb_id) and (d / "product").read_text().strip() == CHESTNUT_USB_PRODUCT:
          return True
      except (OSError, ValueError):
        pass
  except Exception:
    pass
  return False


def _sigint(signum, frame):
  # the manager stopping modeld while Parallax starts (the car turned off) is not a failed start
  _update_state(lambda s: s.pop("starting", None))
  signal.default_int_handler(signum, frame)


def choose(env=None, wait_s=EGPU_WAIT_S, egpu=None, clock=time.monotonic, sleep=time.sleep, agnos=None) -> bool:
  """Whether this modeld runs Parallax. Never raises: any doubt is the normal model. Only on a comma (off a comma
  modeld reads nothing here)."""
  try:
    if agnos is None:
      from openpilot.common.hardware import AGNOS as agnos
    if not agnos:
      return False
    env = os.environ if env is None else env
    current = state()
    if env.get(SMALL_ONLY_ENV) == "1":
      if current.get("starting"):
        # the manager restarted modeld on the small model after Parallax asked for it: a failed start, tried again next drive
        def fell_back(s):
          s.pop("starting", None)
          s["last"] = {"time": _wall(), "why": "couldn't start: " + s.pop("load_error", "loading took too long")}
        _update_state(fell_back)
      return False
    if settings()["head"] == "off" or not files_ready():
      return False
    if current.get("failed"):
      return False
    if current.get("starting"):
      def failed(s):
        s.pop("starting", None)
        s["failed"] = {"time": _wall(), "why": "the last start with Parallax stopped before it loaded"}
      _update_state(failed)
      return False
    egpu = egpu or _egpu_present
    end = clock() + wait_s
    while not egpu():
      if clock() >= end:
        return False
      sleep(.1)
    _update_state(lambda s: s.update(starting=_wall()))
    try:
      signal.signal(signal.SIGINT, _sigint)
    except ValueError:
      pass                                 # not the main thread (tests)
    return True
  except Exception:
    return False


ON = False            # set by modeld's hook as it is imported (parallax_mode.ON = parallax_mode.choose()), nowhere else


def model_id() -> str:
  return "parallax-" + settings()["head"]


def startup(laboratory_request, selection, chestnut: bool, requested_model_id: str):
  """modeld's hook right after CHESTNUT: with Parallax, the eGPU path without a catalog model or a Laboratory pair, no
  small model loaded beside it (it can't run on this tinygrad), and Parallax as the requested model (so the load receipt
  doesn't call it a failed selection)."""
  if not ON:
    return laboratory_request, selection, chestnut, requested_model_id
  import dataclasses
  return None, dataclasses.replace(selection, big_path=None, small_path=None, allow_big=True), True, model_id()


def load(cam_w: int, cam_h: int, host: dict):
  """modeld's load_big with Parallax: comma's model on the eGPU, warmed up. Raises when it can't (modeld then exits
  with the fallback code)."""
  try:
    from openpilot.starpilot.system.starview.parallax_model import ParallaxModelState
    from openpilot.starpilot.system.starview.parallax_views import lean
    current = settings()
    model = ParallaxModelState(cam_w, cam_h, current["head"], current["mic"], host, DIR, side=current["side"],
                               aim=current["aim"], cabin=current["cabin"])
    model.warmup()
    lean()
  except Exception as e:
    error = f"{type(e).__name__}: {e}"[:200]
    _update_state(lambda s: s.update(load_error=error))     # for the small-model restart to report (choose())
    raise
  def loaded(s):
    s.pop("starting", None)
    s.pop("load_error", None)
    s["loaded"] = _wall()
  _update_state(loaded)
  return model


def is_parallax(model) -> bool:
  return bool(getattr(model, "parallax", False))


def lost(model):
  """modeld's hook first in the except after a failed eGPU run: Parallax has no small model in this process, so it ends
  the process with the fallback code; the manager starts modeld on the small model for the rest of the drive."""
  if not is_parallax(model):
    return
  exc = sys.exc_info()[1]
  why = "the eGPU failed while driving" + (f": {type(exc).__name__}: {exc}"[:200] if exc is not None else "")
  _update_state(lambda s: s.update(last={"time": _wall(), "why": why}))
  try:
    from openpilot.common.swaglog import cloudlog
    cloudlog.exception("parallax: " + why)
  except Exception:
    pass
  from openpilot.starpilot.models.recovery import STARTUP_FALLBACK_EXIT
  os._exit(STARTUP_FALLBACK_EXIT)


def frame(model, sm, meta_main, meta_extra, use_extra_client: bool, calibration_seen: bool):
  """modeld's hook before the run: this frame's inputs for Parallax (its own calibration, the cameras of the side view
  and the windows, the microphone)."""
  if is_parallax(model):
    model.frame(sm, meta_main, meta_extra, use_extra_client, calibration_seen)


def drive(model, modelv2_send, sm, prev_action):
  """modeld's hook after the modelV2 message is filled: while Parallax drives, its action replaces Big's in the message
  and becomes prev_action. Never raises."""
  if not is_parallax(model):
    return prev_action
  try:
    return model.drive(modelv2_send, sm, prev_action)
  except Exception:
    try:
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception("parallax: drive failed")
    except Exception:
      pass
    return prev_action


def write_status(value: dict, path=None):
  try:
    _write_json(path or STATUS, value)
  except OSError:
    pass


def driving_now(path=None, max_age_s=2., now=None) -> bool:
  """Parallax steering right now (its status fresh and driving): Low Speed Smoothing steps aside then."""
  status = _read_json(path or STATUS, {})
  t = status.get("t")
  now = _wall() if now is None else now
  return bool(status.get("driving")) and isinstance(t, (int, float)) and 0 <= now - t <= max_age_s


# --- Galaxy's rows (feature_settings_owner: TORQUE page, after Finish turns; and their apply) ---

def _capability(owner, key):
  from openpilot.starpilot.feature_capabilities import lateral_supported
  cp = owner.vehicle_params()
  if cp is None or not lateral_supported(cp):
    return None
  return (str(cp.carFingerprint), str(cp.steerControlType), key)


def _when(t) -> str:
  try:
    import datetime
    return datetime.datetime.fromtimestamp(float(t)).strftime("%b %-d, %-I:%M %p")
  except (TypeError, ValueError, OverflowError, OSError):
    return "on a drive"


def status_line(current=None) -> str:
  current = state() if current is None else current
  if not files_ready():
    return ("Model files not downloaded yet: over SSH run " +
            "python3 -m openpilot.starpilot.system.starview.parallax_mode download")
  failed = current.get("failed")
  if isinstance(failed, dict):
    return f"Off since {_when(failed.get('time'))}: {failed.get('why', '?')}. Choose it again to retry."
  last = current.get("last")
  if isinstance(last, dict):
    return f"Model files ready. Last fallback {_when(last.get('time'))}: {last.get('why', '?')}."
  return "Model files ready."


def rows(owner, configurable: bool) -> tuple:
  from openpilot.starpilot.ui.feature_settings_state import FeatureRow
  capability = _capability(owner, KEY)
  if capability is None:
    return ()
  current = settings()
  head = next(label for label, value in HEADS.items() if value == current["head"])
  aim = next(label for label, value in AIM_CHOICES.items() if value == current["aim"])
  available = bool(configurable and owner.authority("parked_preferences"))
  return (FeatureRow(KEY, LABEL, head, head.encode(), CHOICES, available=available, default_value="Off",
                     vehicle_fingerprint=owner.vehicle_fingerprint(), capability=capability,
                     reason=REASON + " " + status_line()),
          FeatureRow(MIC_KEY, MIC_LABEL, "On" if current["mic"] else "Off", b"1" if current["mic"] else b"0", ("Off", "On"),
                     available=available, default_value="On", vehicle_fingerprint=owner.vehicle_fingerprint(),
                     capability=_capability(owner, MIC_KEY), reason=MIC_REASON),
          FeatureRow(SIDE_KEY, SIDE_LABEL, "On" if current["side"] else "Off", b"1" if current["side"] else b"0",
                     ("Off", "On"), available=available, default_value="On", vehicle_fingerprint=owner.vehicle_fingerprint(),
                     capability=_capability(owner, SIDE_KEY), reason=SIDE_REASON),
          FeatureRow(CABIN_KEY, CABIN_LABEL, "On" if current["cabin"] else "Off", b"1" if current["cabin"] else b"0",
                     ("Off", "On"), available=available, default_value="On", vehicle_fingerprint=owner.vehicle_fingerprint(),
                     capability=_capability(owner, CABIN_KEY), reason=CABIN_REASON),
          FeatureRow(AIM_KEY, AIM_LABEL, aim, aim.encode(), tuple(AIM_CHOICES), available=available, default_value="Off",
                     vehicle_fingerprint=owner.vehicle_fingerprint(), capability=_capability(owner, AIM_KEY),
                     reason=AIM_REASON),)


def apply(owner, request) -> bool:
  current = {row.key: row for row in rows(owner, owner.authority("preferences"))}
  row = current.get(request.key)
  if (row is None or request.value not in row.choices or not row.available or request.expected != row.source or
      request.vehicle_fingerprint != owner.vehicle_fingerprint() or request.capability != row.capability or
      request.related_source is not None or request.dependencies or request.display_unit or request.direction):
    return False
  try:
    if request.key == KEY:
      save_settings(head=HEADS[request.value])
      # a choice made after a failed start is a new try
      _update_state(lambda s: (s.pop("failed", None), s.pop("starting", None), s.pop("last", None)))
    elif request.key == MIC_KEY:
      save_settings(mic=request.value == "On")
    elif request.key == AIM_KEY:
      save_settings(aim=AIM_CHOICES[request.value])
    elif request.key == CABIN_KEY:
      save_settings(cabin=request.value == "On")
    else:
      save_settings(side=request.value == "On")
  except OSError:
    return False
  return True


# --- over SSH ---

def main(argv=None) -> int:
  argv = sys.argv[1:] if argv is None else argv
  command = argv[0] if argv else "status"
  if command == "download":
    return 0 if download() else 1
  if command in ("off", "v3", "v4"):
    save_settings(head=command)
    _update_state(lambda s: (s.pop("failed", None), s.pop("starting", None), s.pop("last", None)))
  elif command in ("mic", "side", "cabin") and len(argv) > 1 and argv[1] in ("on", "off"):
    save_settings(**{command: argv[1] == "on"})
  elif command == "aim" and len(argv) > 1 and argv[1] in ("off", "0.1", "0.2", "0.3"):
    save_settings(aim=0. if argv[1] == "off" else float(argv[1]))
  elif command != "status":
    print("usage: parallax_mode [status | download | off | v3 | v4 | mic on|off | side on|off | cabin on|off | " +
          "aim off|0.1|0.2|0.3]")
    return 2
  current = settings()
  aim = f"{current['aim']} s" if current["aim"] else "off"
  print(f"Parallax: {current['head']}, microphone {'on' if current['mic'] else 'off'}, side view " +
        f"{'on' if current['side'] else 'off'}, side windows {'on' if current['cabin'] else 'off'}, aims ahead {aim} " +
        "(from the next start)")
  print(status_line())
  live = _read_json(STATUS, {})
  if live:
    age = _wall() - live.get("t", 0)
    print("now: " + json.dumps(live) + (f" ({age:.0f} s ago)" if age > 2 else ""))
  return 0


if __name__ == "__main__":
  sys.exit(main())
