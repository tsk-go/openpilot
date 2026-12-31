"""The StarView / StarLock pairing QR on the comma four's Device page (patch 118): the link, the button, the page and
the hook. Upstream's UI modules need raylib, so they are stood in for here."""
import ast
import sys
import types
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from openpilot.starpilot.system.starview import comma_pair, pairing

REPO = Path(__file__).resolve().parents[5]


class Params:
  def __init__(self, dongle):
    self.dongle = dongle

  def get(self, key):
    assert key == "DongleId"
    return self.dongle


def test_the_qr_holds_the_same_link_as_the_terminals(monkeypatch):
  monkeypatch.setattr(pairing, "get_key", lambda: "k" * 43)
  monkeypatch.setattr(pairing, "pairing_hosts", lambda: ["192.168.42.129", "192.168.1.20"])
  for dongle in ("abc123", b"abc123"):
    u = urlparse(comma_pair.uri(Params(dongle)))
    q = parse_qs(u.query)
    assert u.scheme == "starview" and u.netloc == "pair"
    assert q["k"] == ["k" * 43] and q["d"] == ["abc123"] and q["h"] == ["192.168.42.129,192.168.1.20"]
  assert comma_pair.uri(Params(dongle="")) == pairing.pairing_uri("")


class Widget:
  def __init__(self, *a, **kw):
    self.args = a
    self.enabled = None
    self.click = None
    self.rect = types.SimpleNamespace(x=0, y=0, width=10, height=10)

  def set_click_callback(self, fn):
    self.click = fn

  def set_enabled(self, fn):
    self.enabled = fn

  def set_rect(self, r):
    self.rect = r


class QR(Widget):
  made = 0

  def __init__(self, url, width=170):
    super().__init__()
    self._url = url
    self._texture = types.SimpleNamespace(id=0)
    QR.made += 1

  def _generate_qr_code(self):
    QR.made += 1
    return types.SimpleNamespace(id=0)


class NavScroller:
  def __init__(self):
    self._scroller = types.SimpleNamespace(items=[], add_widgets=lambda ws: self._scroller.items.extend(ws))
    self._rect = types.SimpleNamespace(height=240)

  def _update_layout_rects(self):
    pass

  def _render(self, rect):
    pass


class Cars:
  def __init__(self, state):
    self.state = state

  def __getitem__(self, key):
    assert key == "carState"
    return types.SimpleNamespace(standstill=self.state["still"])


@pytest.fixture
def ui(monkeypatch):
  pushed, offroad = [], {"v": True, "still": False}
  app = types.SimpleNamespace(texture=lambda name, w, h: name, push_widget=pushed.append)
  mods = {
    "openpilot.selfdrive.ui.mici.widgets.button": types.SimpleNamespace(BigButton=Widget, GreyBigButton=Widget),
    "openpilot.selfdrive.ui.mici.widgets.qr": types.SimpleNamespace(QR=QR),
    "openpilot.selfdrive.ui.ui_state": types.SimpleNamespace(ui_state=types.SimpleNamespace(
      is_offroad=lambda: offroad["v"], sm=Cars(offroad))),
    "openpilot.system.ui.lib.application": types.SimpleNamespace(gui_app=app),
    "openpilot.system.ui.widgets.scroller": types.SimpleNamespace(NavScroller=NavScroller),
    "openpilot.starpilot.ui.raylib": types.SimpleNamespace(rl=types.SimpleNamespace(Rectangle=lambda *a: a,
                                                                                    unload_texture=lambda t: None)),
  }
  for name, mod in mods.items():
    monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    for k, v in vars(mod).items():
      setattr(sys.modules[name], k, v)
  monkeypatch.setattr(comma_pair, "_page_class", None)
  monkeypatch.setattr(comma_pair, "uri", lambda params=None: "starview://pair?k=x")
  return pushed, offroad


def test_the_button_sits_after_pair_to_connect_and_only_parked(ui):
  pushed, offroad = ui
  pair, other = object(), object()
  controls = ["info", pair, other]
  button = comma_pair.add(controls, pair)
  assert controls == ["info", pair, button, other]
  assert button.args == (comma_pair.LABEL, comma_pair.VALUE, comma_pair.ICON) and button.deck_title == "StarView pairing"
  assert button.enabled()
  offroad["v"] = False
  assert not button.enabled()                                       # driving
  offroad["still"] = True
  assert button.enabled()                                           # the car on, standing still
  button.click()
  assert len(pushed) == 1 and pushed[0]._qr._url == "starview://pair?k=x"
  assert len(pushed[0]._scroller.items) == 3


def test_the_page_makes_its_code_again_every_30_s(ui, monkeypatch):
  clock = {"t": 1000.0}
  monkeypatch.setattr(comma_pair.time, "monotonic", lambda: clock["t"])
  p = comma_pair.page()
  made = QR.made
  p._render(None)
  assert QR.made == made
  clock["t"] += 31
  p._render(None)
  assert QR.made == made + 1


def test_a_missing_ui_never_breaks_the_device_page(monkeypatch):
  monkeypatch.setitem(sys.modules, "openpilot.selfdrive.ui.mici.widgets.button", None)
  controls = ["a"]
  assert comma_pair.add(controls, "a") is None and controls == ["a"]


def test_hook_in_place():
  path = REPO / "openpilot/selfdrive/ui/mici/layouts/settings/device/device_layout.py"
  src = path.read_text()
  assert "from openpilot.starpilot.system.starview import comma_pair  # fork" in src
  tree = ast.parse(src)
  init = next(n for c in ast.walk(tree) if isinstance(c, ast.ClassDef) and c.name == "DeviceLayoutMici"
              for n in c.body if isinstance(n, ast.FunctionDef) and n.name == "__init__")
  body = ast.unparse(init)
  assert body.index("controls = [") < body.index("comma_pair.add(controls, self._pairing_button)") < \
    body.index("self._scroller.add_widgets(controls)")


def test_the_tablet_gets_the_link_only_after_proving_the_key(monkeypatch):
  from openpilot.starpilot.system.starview import starviewd
  from openpilot.starpilot.system.starview.tests.test_starviewd_control import make_hub
  monkeypatch.setattr(comma_pair, "uri", lambda params=None: "starview://pair?k=secret")
  hub = make_hub()
  assert not hub.control({"action": "pair_link"})["ok"]                       # the bare USB link: no key handed out
  assert not hub.control({"action": "pair_link", "_keyed": False})["ok"]
  assert hub.control({"action": "pair_link", "_keyed": True}) == {"ok": True, "uri": "starview://pair?k=secret"}
  src = Path(starviewd.__file__).read_text()
  assert 'c.keyed = pairing.session_valid(request.remote or "", _request_session(request))' in src
  assert 'req["_keyed"] = bool(getattr(c, "keyed", False))' in src


class Menu:
  """umbra's StarCompactSettings, as far as a tap goes."""
  def __init__(self, folder, page, press, release_log):
    self.folder, self.page_index, self.umbra_press = folder, page, press
    self.rect = types.SimpleNamespace(x=0, y=0)
    self.session = types.SimpleNamespace(_settings_gesture_snapshot=lambda: object(), notice="", notice_until=0)
    self.release_log = release_log

  def _handle_mouse_release(self, mouse_pos):
    self.release_log.append((self.folder, self.page_index, mouse_pos.x, mouse_pos.y))


def at(x, y):
  return types.SimpleNamespace(x=x, y=y)


def test_the_card_in_settings_device_opens_the_code(ui, monkeypatch):
  pushed, offroad = ui
  groups = {"Device": ("Connections", "Galaxy", "Visuals", "System"), "System": ("Display",)}
  source = {"Display": "Device"}
  cls = type("Settings", (Menu,), {"_handle_mouse_release": Menu._handle_mouse_release})
  assert comma_pair.umbra(cls, groups, source) and comma_pair.umbra(cls, groups, source)   # twice = once
  assert groups["Device"] == ("Connections", "Galaxy", "Visuals", "System", "StarView & StarLock")
  assert source["StarView & StarLock"] == "Device"           # never upstream's KeyError, should a tap get past us
  log = []
  m = cls("Device", 2, (260, 100, None), log)                  # page 3: our card alone, full width
  m._handle_mouse_release(at(262, 104))
  assert len(pushed) == 1 and pushed[0]._qr._url == "starview://pair?k=x" and m.umbra_press is None and log == []
  m = cls("Device", 2, (300, 100, None), log)                  # a swipe goes to upstream (page turns)
  m._handle_mouse_release(at(150, 100))
  m = cls("Device", 0, (100, 100, None), log)                  # Connections: upstream's
  m._handle_mouse_release(at(100, 100))
  m = cls("System", 2, (260, 100, None), log)                  # another folder: upstream's
  m._handle_mouse_release(at(260, 100))
  m = cls("Device", 2, (260, 230, None), log)                  # the page dots: upstream's
  m._handle_mouse_release(at(262, 231))
  assert len(log) == 4 and len(pushed) == 1
  offroad["v"] = False                                         # driving: a note instead of the code
  m = cls("Device", 2, (260, 100, None), log)
  m._handle_mouse_release(at(260, 100))
  assert len(pushed) == 1 and m.session.notice == comma_pair.NOTICE and len(log) == 4


def test_a_broken_menu_never_gets_the_card(monkeypatch):
  groups, source = {"Device": ("Connections",)}, {}
  assert not comma_pair.umbra(object, groups, source)          # no release to wrap
  assert groups == {"Device": ("Connections",)} and source == {}


def test_menu_hook_in_place():
  src = (REPO / "openpilot/starpilot/ui/umbra/settings.py").read_text()
  assert "from openpilot.starpilot.system.starview import comma_pair  # fork" in src
  release = "cls._render, cls._handle_mouse_press, cls._handle_mouse_release = render, press, release"
  hook = "comma_pair.umbra(cls, GROUPS, SOURCE)  # fork"
  assert release in src and hook in src and src.index(release) < src.index(hook)


# ---- the comma 3X's big screen (Ford patch F3) ----

class PairingDialog:
  """Upstream's big pairing window, as far as ours leans on it."""
  QR_REFRESH_INTERVAL = 300

  def __init__(self):
    self.qr_texture = None

  def _generate_qr_code(self):
    raise AssertionError("upstream's: comma connect's code")

  def _update_state(self):
    raise AssertionError("upstream's: closes once comma connect is paired")


@pytest.fixture
def big(ui, monkeypatch):
  pushed, offroad = ui
  dropped = []
  app = sys.modules["openpilot.system.ui.lib.application"].gui_app
  app.get_active_widget = lambda: pushed[-1] if pushed else None
  app.pop_widget = lambda: pushed.pop()
  sys.modules["openpilot.system.ui.lib.application"].FontWeight = object()
  for name, members in {
    "openpilot.system.ui.widgets.list_view": {"button_item": lambda title, text, description, callback: types.SimpleNamespace(
      title=title, text=text, description=description, callback=callback)},
    "openpilot.system.ui.widgets.confirm_dialog": {"alert_dialog": lambda message: ("alert", message)},
    "openpilot.selfdrive.ui.widgets.pairing_dialog": {"PairingDialog": PairingDialog},
    "openpilot.system.ui.lib.text_measure": {"measure_text_cached": None},
    "openpilot.system.ui.lib.wrap_text": {"wrap_text": None},
    "openpilot.common.qrcode": {"make_texture": lambda text: types.SimpleNamespace(id=7, text=text)},
    "openpilot.starpilot.ui.raylib": {"rl": types.SimpleNamespace(unload_texture=lambda t: dropped.append(t.text))},
  }.items():
    monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    vars(sys.modules[name]).update(members)
  monkeypatch.setattr(comma_pair, "_large_class", None)
  offroad["dropped"] = dropped
  return pushed, offroad


def test_the_3x_row_sits_after_pair_device_and_opens_the_code(big):
  pushed, offroad = big
  pair, other = object(), object()
  items = ["dongle", pair, other]
  row = comma_pair.add_large(items, pair)
  assert items == ["dongle", pair, row, other] and row.title == "StarView & StarLock" and row.text == "SHOW CODE"
  row.callback()
  assert len(pushed) == 1 and isinstance(pushed[0], PairingDialog)
  window = pushed[0]
  assert window.QR_REFRESH_INTERVAL == comma_pair.REFRESH_S
  window._generate_qr_code()
  assert window.qr_texture.text == "starview://pair?k=x" and offroad["dropped"] == []
  window._generate_qr_code()                                                # made again: the old one is let go
  assert window.qr_texture.id == 7 and offroad["dropped"] == ["starview://pair?k=x"]
  assert comma_pair.add_large(items2 := ["a"], pair) is items2[-1]          # no "Pair Device": at the end


def test_the_3x_shows_the_code_only_parked_or_standing_and_closes_driving_off(big):
  pushed, offroad = big
  offroad["v"] = False
  comma_pair.open_large()
  assert pushed == [("alert", comma_pair.NOTICE)]                           # driving: a note, no code
  pushed.clear()
  offroad["still"] = True
  comma_pair.open_large()                                                   # the car on, standing still
  window = pushed[0]
  window._update_state()
  assert pushed == [window]
  offroad["still"] = False
  pushed.append("something on top")
  window._update_state()
  assert pushed == [window, "something on top"]                             # never closes another window
  pushed.pop()
  window._update_state()
  assert pushed == []


def test_a_missing_big_ui_never_breaks_the_3x_page(monkeypatch):
  monkeypatch.setitem(sys.modules, "openpilot.system.ui.widgets.list_view", None)
  items = ["a"]
  assert comma_pair.add_large(items, "a") is None and items == ["a"]


def test_3x_hook_in_place_and_upstreams_window_is_as_we_use_it():
  src = (REPO / "openpilot/selfdrive/ui/layouts/settings/device.py").read_text()
  assert "from openpilot.starpilot.system.starview import comma_pair  # fork" in src
  init = next(n for c in ast.walk(ast.parse(src)) if isinstance(c, ast.ClassDef) and c.name == "DeviceLayout"
              for n in c.body if isinstance(n, ast.FunctionDef) and n.name == "_initialize_items")
  body = ast.unparse(init)
  assert body.index("items = [") < body.index("comma_pair.add_large(items, self._pair_device_btn)") < body.index("return items")
  src = (REPO / "openpilot/selfdrive/ui/widgets/pairing_dialog.py").read_text()
  window = next(c for c in ast.walk(ast.parse(src)) if isinstance(c, ast.ClassDef) and c.name == "PairingDialog")
  methods = {n.name: ast.unparse(n) for n in window.body if isinstance(n, ast.FunctionDef)}
  assert {"_generate_qr_code", "_check_qr_refresh", "_render_qr_code", "_render_instructions", "_update_state", "_render"} <= set(methods)
  assert "self.qr_texture = make_texture(" in methods["_generate_qr_code"] and "self.qr_texture" in methods["_render_qr_code"]
  assert "self.QR_REFRESH_INTERVAL" in methods["_check_qr_refresh"] and "self._generate_qr_code()" in methods["_check_qr_refresh"]
  assert "self._close_btn" in methods["__init__"] and "self.qr_texture" in methods["__init__"]
