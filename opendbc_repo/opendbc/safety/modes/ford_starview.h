#pragma once

#include "opendbc/safety/declarations.h"
#include "opendbc/safety/modes/ford_aol.h"

// StarView (branch ford-interceptor, patch F5), kept out of ford.h so a sync meets only three lines there. The Police
// Interceptor Utility has no windshield camera, so nothing is plugged in on the comma's camera side - and a CAN message
// nobody answers is sent again and again. Passing the car's ~1900 messages a second on to it filled that queue for good,
// and the panda takes nothing from the comma while any of its three queues is full: openpilot's lane messages never got
// out (owner's log, Dec 30). So: no camera heard within 50 ms of the relay opening (a Ford camera sends every 10 - 20 ms)
// -> stop passing the car's messages on, until one is heard. With a camera there nothing changes.
#define FORD_STARVIEW_CAMERA_WAIT_US 50000U

static bool ford_starview_camera_heard = false;
static bool ford_starview_no_camera = false;
static uint32_t ford_starview_start_ts = 0U;

static void ford_starview_reset(void) {
  ford_starview_camera_heard = false;
  ford_starview_no_camera = false;
  ford_starview_start_ts = microsecond_timer_get();
}

static bool ford_starview_fwd(int bus, int addr) {
  if (bus == 2) {
    ford_starview_camera_heard = true;
    ford_starview_no_camera = false;
  } else if (!ford_starview_camera_heard &&
             (safety_get_ts_elapsed(microsecond_timer_get(), ford_starview_start_ts) > FORD_STARVIEW_CAMERA_WAIT_US)) {
    ford_starview_no_camera = true;  // kept: the timer wraps every 72 minutes
  } else {
  }
  return ((bus == 0) && ford_starview_no_camera) || ford_aol_fwd(bus, addr);
}
