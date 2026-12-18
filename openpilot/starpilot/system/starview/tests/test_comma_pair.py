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


@pytest.fixture
def ui(monkeypatch):
  pushed, offroad = [], {"v": True}
  app = types.SimpleNamespace(texture=lambda name, w, h: name, push_widget=pushed.append)
  mods = {
    "openpilot.selfdrive.ui.mici.widgets.button": types.SimpleNamespace(BigButton=Widget, GreyBigButton=Widget),
    "openpilot.selfdrive.ui.mici.widgets.qr": types.SimpleNamespace(QR=QR),
    "openpilot.selfdrive.ui.ui_state": types.SimpleNamespace(ui_state=types.SimpleNamespace(is_offroad=lambda: offroad["v"])),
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
  assert not button.enabled()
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
