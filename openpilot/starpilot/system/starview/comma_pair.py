"""The StarView / StarLock pairing QR code on the comma's own screen again (patch 118, Dec 18; owner: "on the device
there used to be somewhere on the device that will show a barcode to scan it for pairing I don't see it anymore",
"Starlock also used to have a barcode for pairing. It's missing").

On StarPilot 6 the comma four's settings had a "starview" button with the QR code (Oct 7, 40844dc87); StarPilot 7's new
screens (Oct 15) left it out, and since then the QR only came from an SSH terminal (`pair.py`) - StarLock's too: both
apps scan the same starview://pair link (pairing.pairing_uri: the key, the port, the dongle id and the comma's
addresses). Now the comma four's Device page has a "StarView & StarLock" button beside "pair to connect" (one hook
line in device_layout.py's DeviceLayoutMici, before its controls go into the page): parked only, it opens a page with
the QR code (made again every 30 s, so a new Wi-Fi address is in it) and a line saying what it pairs.

The page is built like upstream's own pairing page (mici's PrimeScroller: a NavScroller with the QR as tall as the
screen and grey info buttons). Upstream's UI modules are imported only when the page is made (they need raylib)."""
import time

LABEL = "starview\n& starlock"
VALUE = "scan to pair"
ICON = "icons_mici/settings/device/pair.png"
DECK_TITLE = "StarView pairing"
REFRESH_S = 30.0


def uri(params=None) -> str:
  """The pairing link the QR code holds (pairing.pairing_uri with this comma's dongle id)."""
  from openpilot.starpilot.system.starview import pairing
  if params is None:
    from openpilot.common.params import Params
    params = Params()
  try:
    dongle = params.get("DongleId") or ""
  except Exception:
    dongle = ""
  if isinstance(dongle, bytes):
    dongle = dongle.decode(errors="ignore")
  return pairing.pairing_uri(dongle)


def add(controls: list, after) -> object | None:
  """DeviceLayoutMici.__init__: the StarView & StarLock button right after `after` (upstream's "pair to connect")."""
  try:
    from openpilot.selfdrive.ui.mici.widgets.button import BigButton
    from openpilot.selfdrive.ui.ui_state import ui_state
    from openpilot.system.ui.lib.application import gui_app
    button = BigButton(LABEL, VALUE, gui_app.texture(ICON, 64, 64))
    button.deck_title = DECK_TITLE
    button.set_click_callback(lambda: gui_app.push_widget(page()))
    button.set_enabled(lambda: ui_state.is_offroad())
    controls.insert(controls.index(after) + 1 if after in controls else len(controls), button)
    return button
  except Exception as e:
    from openpilot.common.swaglog import cloudlog
    cloudlog.warning(f"starview: pairing button left out: {e}")
    return None


_page_class = None


def page():
  """A new pairing page (the class is made on first use)."""
  global _page_class
  if _page_class is None:
    _page_class = _make_page_class()
  return _page_class()


def _make_page_class():
  from openpilot.starpilot.ui.raylib import rl
  from openpilot.selfdrive.ui.mici.widgets.button import GreyBigButton
  from openpilot.selfdrive.ui.mici.widgets.qr import QR
  from openpilot.system.ui.lib.application import gui_app
  from openpilot.system.ui.widgets.scroller import NavScroller

  class StarViewPairScroller(NavScroller):
    """The QR code as tall as the screen, then what it pairs (upstream's PrimeScroller, unpaired)."""

    def __init__(self):
      super().__init__()
      self._made = time.monotonic()
      self._qr = QR(uri())
      self._scroller.scroll_indicator_start_after = self._qr
      self._scroller.add_widgets([
        self._qr,
        GreyBigButton("starview\n& starlock", "scan with the app",
                      gui_app.texture("icons_mici/settings/device/green_settings.png", 64, 64)),
        GreyBigButton("", "pairs StarView on a tablet or phone, and StarLock: the same code for both."),
      ])

    def _update_layout_rects(self):
      super()._update_layout_rects()
      self._qr.set_rect(rl.Rectangle(self._qr.rect.x, self._qr.rect.y, self._rect.height, self._rect.height))

    def _render(self, rect):
      now = time.monotonic()
      if now - self._made >= REFRESH_S:
        self._made = now
        self._qr._url = uri()
        if self._qr._texture and self._qr._texture.id != 0:
          rl.unload_texture(self._qr._texture)
        self._qr._texture = self._qr._generate_qr_code()
      super()._render(rect)

  return StarViewPairScroller
