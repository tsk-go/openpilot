#pragma once

// StarView (branch ford-interceptor, patch F8). The Police Interceptor Utility has no windshield camera, and its brake
// module (ABS) set to adaptive cruise wants to hear one from the first seconds after the key turns on: found on the car
// Dec 30, with the camera's messages there from the start it accepts, without them it refuses braking and cruise until the next
// start, whatever comes later. openpilot begins about ten seconds after the key, much later when the comma was asleep. So the
// panda says it by itself: the three messages a real Explorer's camera sends to the ABS, exactly as they are with nothing going
// on (no brake, no gas, no request in any of them), and one for the dashboard, as long as the key is on and nobody else says them.
// - ACCDATA (0x186, 50 times a second) is openpilot's as soon as it sends it: ours stops, and comes back 0.1 s after
//   openpilot's last one (openpilot restarting) - but never while the car's cruise is engaged: openpilot gone then has
//   to look to the brakes the way it always did, not like a camera with nothing to ask.
// - ACCDATA_2 (0x187, 50 a second) and Image_Processing_Data (0x451, once a second): openpilot never sends these.
// - ACCDATA_3 (0x18A, 5 a second, patch F10) is for the dashboard: the camera remembers the driver's choice of normal or adaptive
//   cruise and says it here. Without it the dashboard greys out that choice, denies adaptive cruise and falls back to normal
//   (openpilot: "Adaptive Cruise Disabled"); with it, it changes at once (on the car, Dec 30). Ours says adaptive and nothing
//   else. openpilot's takes its place - it sends none in Park - and ours is back half a second after openpilot's last one,
//   but not while cruise is engaged with openpilot gone.
// - A camera heard (six of its messages in an eighth of a second, it sends twelve): nothing more from us until the panda
//   restarts. The camera's side counts only with the relay open: closed, it is one wire with the car's and hears our own.
// The clock is the ABS's own speed message, 50 a second: no ABS awake, nothing sent. Only in the images that go by the car's own
// key (opendbc/safety/modes/ford_starview_key.h, patch F7: "Use CAN Ignition Only"); every other image is unchanged.

#if defined(PANDA_IGNORE_IGNITION_LINE) && defined(STM32H7) && !defined(PANDA_GM_REMOTE_START_C9) && \
    !defined(PANDA_HKG_REMOTE_START) && !defined(PANDA_TESLA_WAKE_ON_CAN)

#define FORD_IDLE_ACC 0x186U     // ACCDATA
#define FORD_IDLE_CMBB 0x187U    // ACCDATA_2
#define FORD_IDLE_IMAGE 0x451U   // Image_Processing_Data
#define FORD_IDLE_DASH 0x18AU    // ACCDATA_3
#define FORD_IDLE_ENGINE 0x165U  // EngBrakeData: the car's cruise
#define FORD_IDLE_CLOCK 0x415U   // BrakeSysFeatures
#define FORD_IDLE_HOST_US 100000U  // five of openpilot's messages
#define FORD_IDLE_HOST_DASH_US 500000U  // two and a half of openpilot's messages
#define FORD_IDLE_QUIET 8U       // ticks, 1 s
#define FORD_IDLE_CAMERA 6U      // messages in one tick: more than the relay's own few ms can let through

static uint8_t ford_idle_camera = 0U;       // a real one's messages: it speaks for itself
static bool ford_idle_engaged = false;      // the car's cruise
static bool ford_idle_host = false;         // openpilot sends ACCDATA
static uint32_t ford_idle_host_ts = 0U;
static bool ford_idle_host_dash = false;    // openpilot sends ACCDATA_3
static uint32_t ford_idle_host_dash_ts = 0U;
static uint32_t ford_idle_beat = 0U;
static uint8_t ford_idle_quiet = FORD_IDLE_QUIET;  // ticks since the last beat
static bool ford_idle_seen = false;         // it is this car: a beat since the panda started

static void ford_idle_send(uint32_t addr, const uint8_t data[8]) {
  CANPacket_t msg = {0};
  msg.addr = addr;
  msg.bus = 0U;
  msg.data_len_code = 8U;
  (void)memcpy(msg.data, data, 8U);
  can_set_checksum(&msg);
  board_can_send(&msg, 0U, true);
}

// every message the panda hears, right after ignition_can_hook (fdcan.h)
static void ford_starview_idle_rx(const CANPacket_t *msg) {
  const bool relay_open = (current_safety_mode != SAFETY_SILENT) && (current_safety_mode != SAFETY_NOOUTPUT) &&
                          (current_safety_mode != SAFETY_ELM327);
  if (((msg->bus == 0U) || ((msg->bus == 2U) && relay_open)) && (ford_idle_camera < FORD_IDLE_CAMERA) &&
      ((msg->addr == FORD_IDLE_ACC) || (msg->addr == FORD_IDLE_CMBB) || (msg->addr == FORD_IDLE_IMAGE))) {
    ford_idle_camera += 1U;
  }
  if (msg_matches(msg, FORD_IDLE_ENGINE, 0U, 8U)) {
    const uint8_t cruise = msg->data[1] & 0x7U;
    ford_idle_engaged = (cruise == 4U) || (cruise == 5U);
  }
  const bool beat = msg_matches(msg, FORD_IDLE_CLOCK, 0U, 8U) && ignition_can && (ford_idle_camera < FORD_IDLE_CAMERA);
  if (beat) {
    ford_idle_quiet = 0U;
    ford_idle_seen = true;
  }
  if (beat && !can_silent) {
    if (ford_idle_host && (get_ts_elapsed(board_microsecond_timer_get(), ford_idle_host_ts) > FORD_IDLE_HOST_US)) {
      ford_idle_host = false;  // kept: the timer wraps every 72 minutes
    }
    if (ford_idle_host_dash && (get_ts_elapsed(board_microsecond_timer_get(), ford_idle_host_dash_ts) > FORD_IDLE_HOST_DASH_US)) {
      ford_idle_host_dash = false;
    }
    if (!ford_idle_host && !ford_idle_engaged) {
      const uint8_t acc[8] = {0x14U, 0x08U, 0U, 0U, 0U, 0U, 0U, 0U};  // openpilot's own with nothing to do
      ford_idle_send(FORD_IDLE_ACC, acc);
    }
    const uint8_t count = (uint8_t)((ford_idle_beat / 5U) % 16U);
    const uint8_t cmbb[8] = {(uint8_t)(0xE3U - count), 0x14U, 0x08U, 0U, 0U, (uint8_t)(count << 4), 0x01U, 0U};
    ford_idle_send(FORD_IDLE_CMBB, cmbb);
    if ((ford_idle_beat % 50U) == 0U) {
      const uint8_t image[8] = {0U, 0x24U, 0x10U, 0U, 0U, 0U, 0U, 0U};
      ford_idle_send(FORD_IDLE_IMAGE, image);
    }
    if (((ford_idle_beat % 10U) == 5U) && !ford_idle_host_dash && (ford_idle_host || !ford_idle_engaged)) {
      const uint8_t dash[8] = {0U, 0U, 0U, 0U, 0x10U, 0U, 0U, 0U};  // AccMemEnbl_B_RqDrv: adaptive
      ford_idle_send(FORD_IDLE_DASH, dash);
    }
    ford_idle_beat = (ford_idle_beat + 1U) % 400U;  // 16 counts of 5, and 50
  }
}

// every message from openpilot, after the safety check (can_comms.h)
static void ford_starview_idle_host(const CANPacket_t *msg) {
  if ((msg->addr == FORD_IDLE_ACC) && (msg->bus == 0U) && (msg->rejected == 0U)) {
    ford_idle_host = true;
    ford_idle_host_ts = board_microsecond_timer_get();
  }
  if ((msg->addr == FORD_IDLE_DASH) && (msg->bus == 0U) && (msg->rejected == 0U)) {
    ford_idle_host_dash = true;
    ford_idle_host_dash_ts = board_microsecond_timer_get();
  }
}

// 8 times a second (main.c). A comma that is still starting (or gone) leaves the panda SILENT, and a silent panda can't send:
// its car side alone is opened while the key is on, and closed again with it. Safety mode, relay and the other sides stay.
static void ford_starview_idle_tick(void) {
  if (ford_idle_camera < FORD_IDLE_CAMERA) {
    ford_idle_camera = 0U;
  }
  if (ford_idle_quiet < FORD_IDLE_QUIET) {
    ford_idle_quiet += 1U;
  }
  // a second without a beat (key off, bus asleep, a real camera); a panda with a permanent fault stays silent, as everywhere
  const bool silent = (ford_idle_quiet >= FORD_IDLE_QUIET) || ((faults & PERMANENT_FAULTS) != 0U);
  if ((current_safety_mode == SAFETY_SILENT) && (can_silent != silent)) {
    can_silent = silent;
    (void)can_init(CAN_NUM_FROM_BUS_NUM(0U));
  }

  // Patch F16. The car's side thrown off the bus (bus-off): its CAN controller stops by itself and says so once. can_clear_send
  // starts it again, but all three share its limit of ten a second, and the empty camera side can have used that up: it stayed off
  // for 3.9 s, until the next safety mode (on the car, Dec 30). Here it is looked at 8 times a second and started again.
  const uint8_t car_side = CAN_NUM_FROM_BUS_NUM(0U);
  if (ford_idle_seen && ((CANIF_FROM_CAN_NUM(car_side)->CCCR & FDCAN_CCCR_INIT) != 0U)) {
    can_health[car_side].can_core_reset_cnt += 1U;
    (void)can_init(car_side);
  }
}

#else
#define ford_starview_idle_rx(msg) ((void)(msg))
#define ford_starview_idle_host(msg) ((void)(msg))
#define ford_starview_idle_tick()
#endif
