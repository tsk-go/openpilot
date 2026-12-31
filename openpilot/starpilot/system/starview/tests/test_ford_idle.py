"""The camera's idle messages the Interceptor's brakes and dashboard want from the key on, sent by the panda itself (branch
ford-interceptor, patches F8, F10), and its car side started again when thrown off the bus (F16): panda/board/ford_starview_idle.h,
compiled here with the panda around it faked."""
import ctypes
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[5]
BOARD = ROOT / "panda/board"
KEY, CLOCK, ENGINE, ACC, CMBB, IMAGE, DASH = 0x3B3, 0x415, 0x165, 0x186, 0x187, 0x451, 0x18A
SILENT, ELM327, FORD, NOOUTPUT = 0, 3, 6, 19
IDLE = {ACC: "1408000000000000", IMAGE: "0024100000000000", DASH: "0000000010000000"}

WRAPPER = """
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include "opendbc/safety/ignition.h"
#define PERMANENT_FAULTS 0x100U
#define CAN_NUM_FROM_BUS_NUM(n) ((n) + 4U)
static uint32_t timer, faults, inits, last_init;
#define FDCAN_CCCR_INIT 1U
static struct { uint32_t CCCR; } side[8];  /* the CAN controllers */
#define CANIF_FROM_CAN_NUM(n) (&side[n])
static struct { uint32_t can_core_reset_cnt; } can_health[8];
uint16_t current_safety_mode;
static bool can_silent = true;
static struct { uint32_t addr; uint8_t bus, len, checked, silent; uint8_t data[8]; } sent[512];
static uint32_t n;
static uint32_t board_microsecond_timer_get(void) { return timer; }
static uint32_t get_ts_elapsed(uint32_t ts, uint32_t ts_last) { return ts - ts_last; }
static void can_set_checksum(CANPacket_t *m) { m->checksum = 0x5AU; }
static bool can_init(uint8_t number) { inits++; last_init = number; side[number].CCCR = 0U; return true; }
static void board_can_send(CANPacket_t *m, uint8_t bus, bool skip) {
  if ((n < 512U) && (m->bus == bus) && (m->checksum == 0x5AU) && skip) {
    sent[n].addr = m->addr; sent[n].bus = bus; sent[n].len = dlc_to_len[m->data_len_code]; sent[n].silent = can_silent;
    (void)memcpy(sent[n].data, m->data, 8);
    n++;
  }
}
#include "board/ford_starview_idle.h"
void rx(uint32_t addr, uint8_t bus, const uint8_t *data) {
  CANPacket_t m = {0};
  m.addr = addr; m.bus = bus; m.data_len_code = 8;
  (void)memcpy(m.data, data, 8);
  ignition_can_hook(&m);
  ford_starview_idle_rx(&m);
}
void host(uint32_t addr, uint8_t bus, uint8_t rejected) {
  CANPacket_t m = {0};
  m.addr = addr; m.bus = bus; m.data_len_code = 8; m.rejected = rejected;
  ford_starview_idle_host(&m);
}
void tick(void) { ford_starview_idle_tick(); }
void at(uint32_t us) { timer = us; }
void mode(uint16_t m) { current_safety_mode = m; can_silent = m == SAFETY_SILENT; }  /* main.c's set_safety_mode */
void fault(uint32_t f) { faults = f; }
void off(uint8_t number) { side[number].CCCR |= FDCAN_CCCR_INIT; }
bool is_off(uint8_t number) { return (side[number].CCCR & FDCAN_CCCR_INIT) != 0U; }
uint32_t core_resets(uint8_t number) { return can_health[number].can_core_reset_cnt; }
bool silent(void) { return can_silent; }
uint32_t resets(void) { return inits; }
uint32_t reset_number(void) { return last_init; }
uint32_t take(uint32_t i, uint32_t *addr, uint8_t *data) {
  uint32_t total = n;
  if (i < n) { *addr = sent[i].addr | ((uint32_t)sent[i].bus << 16) | ((uint32_t)sent[i].silent << 24); (void)memcpy(data, sent[i].data, 8); }
  return total;
}
void clear(void) { n = 0U; }
"""


def build(tmp, *flags):
  compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
  if compiler is None:
    pytest.skip("no C compiler")
  source, lib = tmp / "idle.c", tmp / "idle.so"
  source.write_text(WRAPPER)
  subprocess.run([compiler, "-shared", "-fPIC", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-variable",
                  "-Wno-unused-parameter", f"-I{ROOT / 'opendbc_repo'}", f"-I{ROOT / 'panda'}", *flags, str(source), "-o", str(lib)], check=True)
  return lib


class Car:
  """The car's bus and the panda's own ticks, in real time order: the clock and the engine's message from the ABS, the key twice a second."""
  def __init__(self, lib, key=1, mode=NOOUTPUT, start=0):
    self.lib = ctypes.CDLL(str(lib))
    self.lib.silent.restype = ctypes.c_bool
    self.t, self.key, self.cruise, self.abs = start, key, 0, True
    self.camera = None   # the bus a real camera is heard on
    self.host = False
    self.host_dash = False
    self.joined = False  # relay closed and every side powered: bus 2 hears what we send on bus 0
    self.mode(mode)

  def mode(self, mode):
    self.now = mode
    self.lib.mode(mode)

  def rx(self, addr, data=bytes(8), bus=0):
    self.lib.rx(addr, bus, data)

  def sent(self):
    out, addr, data = [], ctypes.c_uint32(), (ctypes.c_uint8 * 8)()
    i = 0
    while i < self.lib.take(i, ctypes.byref(addr), data):
      out.append((addr.value & 0xFFFF, bytes(data).hex()))
      assert addr.value >> 16 == 0, "on the car's bus, and never while silent"
      i += 1
    self.lib.clear()
    return out

  def run(self, seconds):
    """-> [(time, addr, data)] of what the panda sent by itself"""
    out = []
    for _ in range(round(seconds * 200)):
      self.lib.at(self.t * 5000 & 0xFFFFFFFF)
      if self.t % 100 == 0:
        self.rx(KEY, bytes([self.key << 4]) + bytes(7))
      if self.abs and self.t % 20 == 0:
        self.rx(ENGINE, bytes([0, self.cruise]) + bytes(6))
      if self.camera is not None and self.t % 4 == 1:
        self.rx(ACC, bytes.fromhex("140401ea04000400"), self.camera)
        self.rx(CMBB, bytes.fromhex("e314080000000100"), self.camera)
      if self.host and self.t % 4 == 2:
        self.lib.host(ACC, 0, 0)
      if self.host_dash and self.t % 40 == 3:
        self.lib.host(DASH, 0, 0)
      if self.abs and self.t % 4 == 0:
        self.rx(CLOCK)
      if self.t % 25 == 24:
        self.lib.tick()
      new = self.sent()
      if self.joined and self.now in (SILENT, NOOUTPUT, ELM327):
        for addr, data in new:
          self.rx(addr, bytes.fromhex(data), 2)
      out += [(self.t / 200, a, d) for a, d in new]
      self.t += 1
    return out


@pytest.fixture
def lib(tmp_path):
  return build(tmp_path, "-DPANDA_IGNORE_IGNITION_LINE", "-DSTM32H7")


def of(sent, addr):
  return [d for _, a, d in sent if a == addr]


def test_everything_the_brakes_want_from_the_key_on(lib):
  car = Car(lib)
  assert car.run(3) == [], "key off: nothing"
  car.key = 4
  t0 = car.t / 200
  sent = car.run(8)
  assert sent[0][0] - t0 < 0.03 and {a for _, a, _ in sent[:3]} == {ACC, CMBB, IMAGE}, "with the first message after the key"
  assert (len(of(sent, ACC)), len(of(sent, CMBB)), len(of(sent, IMAGE))) == (400, 400, 8)
  assert set(of(sent, ACC)) == {IDLE[ACC]} and set(of(sent, IMAGE)) == {IDLE[IMAGE]}
  assert of(sent, DASH) == [IDLE[DASH]] * 40, "five times a second, like the camera's"
  assert next(t for t, a, _ in sent if a == DASH) - t0 < 0.25
  while car.t % 100:  # to the car's next word on its key
    car.run(0.005)
  car.key = 1
  assert car.run(3) == [], "the key off ends it at once"


def test_the_collision_message_counts_like_a_real_explorers(lib):
  frames = [bytes.fromhex(d) for d in of(Car(lib, key=4).run(5), CMBB)]
  for i, f in enumerate(frames):
    n = i // 5 % 16                        # up by one every 100 ms
    assert f == bytes([0xE3 - n, 0x14, 0x08, 0, 0, n << 4, 0x01, 0])


def test_none_of_them_asks_for_anything(lib):
  """read with the car's own dictionary"""
  can = pytest.importorskip("opendbc.can")
  names = {ACC: "ACCDATA", CMBB: "ACCDATA_2", IMAGE: "Image_Processing_Data", DASH: "ACCDATA_3"}
  parser = can.CANParser("ford_lincoln_base_pt", [(name, 0) for name in names.values()], 0)
  for i, (_, addr, data) in enumerate(Car(lib, key=4).run(4)):
    parser.update([(i + 1, [(addr, bytes.fromhex(data), 0)])])
    v = parser.vl[names[addr]]
    if addr == ACC:
      assert v["AccPrpl_A_Rq"] == -5.0 and abs(v["AccBrkTot_A_Rq"]) < 0.01, "no gas, no brake"
      asks = ["Cmbb_B_Enbl", "AccBrkPrchg_B_Rq", "AccBrkDecel_B_Rq", "AccStopStat_B_Rq", "AccResumEnbl_B_Rq", "AccCancl_B_Rq", "AccDeny_B_Rq",
              "AccBrkPrkEl_B_Rq", "AccBrkPulse_B_Rq", "CmbbEngTqMn_B_Rq", "AccVeh_V_Trg"]
    elif addr == CMBB:
      assert abs(v["CmbbBrkDecel_A_Rq"]) < 0.01
      asks = ["CmbbBrkPrchg_D_Rq", "CmbbBrkDecel_B_Rq", "CmbbBaSens_D_Rq", "HudBlk1_B_Rq", "HudBlk2_B_Rq", "HudBlk3_B_Rq"]
    elif addr == DASH:
      assert v["AccMemEnbl_B_RqDrv"] == 1, "adaptive"
      asks = [x for x in v if x != "AccMemEnbl_B_RqDrv"]
      assert len(asks) > 20, "and nothing else"
    else:
      asks = ["BrkDecel_B_RqRba", "BrkEnbl_B_RqRba", "RbaMsg_D_Rq", "RbaAlrt_D_Dsply"]
    assert [v[x] for x in asks] == [0] * len(asks), names[addr]


def test_the_idle_cruise_message_is_openpilots_own(lib):
  can, fordcan = pytest.importorskip("opendbc.can"), pytest.importorskip("opendbc.car.ford.fordcan")
  bus = type("Bus", (), {"main": 0})()
  msg = fordcan.create_acc_msg(can.CANPacker("ford_lincoln_base_pt"), bus, False, -5.0, 0.0, False, False, 0.0)
  assert (msg[0], bytes(msg[1]).hex()) == (ACC, IDLE[ACC])


def test_openpilot_takes_over_and_leaves(lib):
  car = Car(lib, key=4)
  car.run(1)
  car.host = True
  car.run(0.05)
  sent = car.run(3)
  assert of(sent, ACC) == [] and len(of(sent, CMBB)) == 150 and len(of(sent, IMAGE)) == 3
  car.host = False
  t0 = car.t / 200
  first = next(t for t, a, _ in car.run(1) if a == ACC)
  assert 0.07 < first - t0 <= 0.13, "back a tenth of a second later: the brakes allow more than half a second"


def test_the_dashboard_hears_openpilot_when_it_speaks(lib):
  car = Car(lib, key=4)
  car.host = True  # in Park it sends the brakes' message only
  assert len(of(car.run(4), DASH)) == 20
  car.host_dash = True
  car.run(0.25)
  assert of(car.run(4), DASH) == []
  car.host_dash = False
  t0 = car.t / 200
  first = next(t for t, a, _ in car.run(2) if a == DASH)
  assert 0.3 < first - t0 <= 0.75, "back half a second after its last one"
  car.host_dash = False
  for _ in range(10):
    car.lib.host(DASH, 0, 1)  # refused by the panda
    car.lib.host(DASH, 2, 0)
    assert len(of(car.run(0.2), DASH)) == 1


def test_the_dashboard_while_cruise_is_engaged(lib):
  car = Car(lib, key=4)
  car.host, car.cruise = True, 5
  car.run(1)
  assert len(of(car.run(2), DASH)) == 10, "openpilot there, but saying nothing to it"
  car.host = False
  car.run(0.2)
  assert of(car.run(2), DASH) == [], "openpilot gone: not covered up"


def test_a_message_the_panda_refused_is_not_openpilot_sending(lib):
  car = Car(lib, key=4)
  for _ in range(20):
    car.lib.host(ACC, 0, 1)
    car.lib.host(ACC, 2, 0)
    car.lib.host(0x3D3, 0, 0)
    assert len(of(car.run(0.02), ACC)) == 1


@pytest.mark.parametrize("cruise,fills", [(0, True), (1, True), (2, True), (3, True), (4, False), (5, False)])
def test_openpilot_gone_while_cruise_is_on_is_not_covered_up(lib, cruise, fills):
  car = Car(lib, key=4)
  car.host, car.cruise = True, cruise
  car.run(1)
  car.host = False
  car.run(0.2)
  assert bool(of(car.run(2), ACC)) == fills
  car.cruise = 1  # the brakes gave up, the car ended its cruise: idle again
  car.run(0.2)
  assert len(of(car.run(1), ACC)) == 50


@pytest.mark.parametrize("bus,mode,stops", [(0, NOOUTPUT, True), (0, SILENT, True), (2, FORD, True), (2, NOOUTPUT, False), (1, FORD, False)])
def test_a_real_camera_speaks_for_itself(lib, bus, mode, stops):
  car = Car(lib, key=4, mode=mode)
  car.camera = bus
  car.run(0.3)
  assert (car.run(3) == []) == stops
  car.camera = None
  assert (car.run(2) == []) == stops, "until the panda restarts"


@pytest.mark.parametrize("mode", [SILENT, NOOUTPUT, ELM327])
def test_our_own_messages_heard_over_the_closed_relay_are_no_camera(lib, mode):
  car = Car(lib, key=4, mode=mode)
  car.joined = True
  car.run(1)
  assert len(of(car.run(4), ACC)) == 200


def test_openpilot_doesnt_take_them_for_a_camera(lib):
  """it knows the Interceptor by hearing no camera, and at the start its camera side hears ours"""
  interceptor = pytest.importorskip("opendbc.car.ford.starview_interceptor")
  ours = {a for _, a, _ in Car(lib, key=4).run(2)}
  assert ours & interceptor.CAMERA_ADDRS == interceptor.PANDA_IDLE_ADDRS
  heard = {bus: {interceptor.EPAS_INFO: 8} for bus in range(8)}
  heard[2].update(dict.fromkeys(ours, 8))
  assert interceptor.detected(interceptor.CAR.FORD_EXPLORER_MK6, heard, [])


def test_the_relay_opening_may_let_a_few_through(lib):
  car = Car(lib, key=4)
  for _ in range(40):  # drives without a restart of the panda
    car.mode(FORD)
    for addr in (ACC, CMBB, IMAGE):
      car.rx(addr, bus=2)
    car.run(0.3)
    car.mode(NOOUTPUT)
    car.run(0.3)
  assert len(of(car.run(1), ACC)) == 50


def test_the_comma_still_starting_opens_only_the_cars_side(lib):
  """asleep, starting or crashed: the panda is SILENT"""
  car = Car(lib, mode=SILENT)
  assert car.run(3) == [] and car.lib.silent() and car.lib.resets() == 0
  car.key = 4
  t0 = car.t / 200
  sent = car.run(3)
  real = of(sent, CMBB)
  assert car.lib.resets() == 1 and car.lib.reset_number() == 4 and not car.lib.silent()
  assert len(real) > 130 and sent[0][0] - t0 < 0.3
  car.key = 1
  car.run(2)
  assert car.lib.silent() and car.lib.resets() == 2, "closed again with the key"
  car.run(5)
  assert car.lib.resets() == 2


def test_modes_openpilot_sets_are_left_alone(lib):
  car = Car(lib, key=4, mode=SILENT)
  car.run(2)
  n = car.lib.resets()
  for mode in (NOOUTPUT, ELM327, FORD, NOOUTPUT):
    car.mode(mode)
    assert len(of(car.run(1), ACC)) == 50 and not car.lib.silent()
  assert car.lib.resets() == n
  car.mode(SILENT)  # openpilot gone
  car.run(1)
  assert not car.lib.silent() and len(of(car.run(1), ACC)) == 50


def test_silent_when_the_cars_bus_is(lib):
  car = Car(lib, key=4, mode=SILENT)
  car.run(2)
  car.abs = False
  assert car.run(3) == [] and car.lib.silent()


def test_a_permanent_fault_keeps_the_panda_silent(lib):
  car = Car(lib, key=4, mode=SILENT)
  car.lib.fault(0x100)
  car.run(2)
  assert car.lib.silent() and car.lib.resets() == 0


@pytest.mark.parametrize("mode", (NOOUTPUT, ELM327, FORD))
def test_the_cars_side_thrown_off_the_bus_is_started_again(lib, mode):
  car = Car(lib, key=4, mode=mode)
  car.lib.is_off.restype = ctypes.c_bool
  car.run(2)
  assert car.lib.resets() == 0 and car.lib.core_resets(4) == 0
  car.lib.off(4)
  car.abs = False  # nothing is heard any more, so nothing else would start it
  car.run(.13)
  assert not car.lib.is_off(4) and car.lib.resets() == 1 and car.lib.reset_number() == 4 and car.lib.core_resets(4) == 1
  car.run(5)
  assert car.lib.resets() == 1
  car.lib.off(6)  # the camera's side is upstream's
  car.run(1)
  assert car.lib.is_off(6) and car.lib.resets() == 1
  car.lib.off(4)  # still, a long time after the last message
  car.run(.13)
  assert not car.lib.is_off(4)


def test_another_car_is_left_to_upstream(lib):
  car = Car(lib, key=4, mode=FORD)
  car.lib.is_off.restype = ctypes.c_bool
  car.abs = False
  car.lib.off(4)
  car.run(3)
  assert car.lib.is_off(4) and car.lib.resets() == 0


def test_the_timer_wraps(lib):
  car = Car(lib, key=4, start=2**32 // 5000 - 300)
  car.host = True
  car.run(1)
  car.host = False
  car.run(0.2)
  sent = car.run(5)
  assert len(of(sent, ACC)) == 250 and len(of(sent, DASH)) == 25


@pytest.mark.parametrize("flags", [
  ["-DSTM32H7"], ["-DSTM32F4", "-DPANDA_IGNORE_IGNITION_LINE"],
  *([f"-D{x}", "-DSTM32H7", "-DPANDA_IGNORE_IGNITION_LINE"] for x in ("PANDA_GM_REMOTE_START_C9", "PANDA_HKG_REMOTE_START", "PANDA_TESLA_WAKE_ON_CAN")),
])
def test_other_images_say_nothing(tmp_path, flags):
  assert Car(build(tmp_path, *flags), key=4, mode=FORD).run(3) == []


def test_hooks():
  def lines(name):
    return [x.strip() for x in (BOARD / name).read_text().splitlines()]
  common, driver, comms, main = (lines(x) for x in ("drivers/can_common.h", "drivers/fdcan.h", "can_comms.h", "main.c"))
  assert common[-3:] == ['#include "board/ford_starview_idle.h"  // fork', "", "#endif  // BOARD_DRIVERS_CAN_COMMON_H"]
  assert driver[driver.index("ignition_can_hook(&to_push);") + 1] == "ford_starview_idle_rx(&to_push);  // fork"
  sends = [i for i, x in enumerate(comms) if x == "board_can_send(&to_push, to_push.bus, false);"]
  assert len(sends) == 2 and all(comms[i + 1] == "ford_starview_idle_host(&to_push);  // fork" for i in sends)
  tick = main.index("static void tick_handler(void) {")
  decimated = main.index("// decimated to 1Hz", tick)
  assert tick < main.index("ford_starview_idle_tick();  // fork") < decimated, "8 times a second"
