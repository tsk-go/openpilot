#pragma once

#include "opendbc/safety/declarations.h"
#include "opendbc/safety/modes/ford_aol.h"

// StarView (branch ford-interceptor, patches F5 and F19), kept out of ford.h so a sync meets only four lines there. The Police
// Interceptor Utility has no windshield camera, so nothing is plugged in on the comma's camera side - and a CAN message
// nobody answers is sent again and again. Passing the car's ~1900 messages a second on to it filled that queue for good,
// and the panda takes nothing from the comma while any of its three queues is full: openpilot's lane messages never got
// out (owner's log, Dec 30). So: no camera heard within 50 ms of the relay opening (a Ford camera sends every 10 - 20 ms)
// -> stop passing the car's messages on, until one is heard. With a camera there nothing changes.
#define FORD_STARVIEW_CAMERA_WAIT_US 50000U

static bool ford_starview_camera_heard = false;
static bool ford_starview_no_camera = false;
static uint32_t ford_starview_start_ts = 0U;

// Patch F19: the Interceptor's path angle in town. BluePilot's check takes at most 0.25 rad of it beside a curvature; its newer one takes
// 0.5 for this car's power steering (L1MC-14D003-AL), bounded by what both together steer for. The same here for a panda that hears no
// camera, at most 10 m/s (22 mph) in each of the last six speed samples: up to 0.5 rad, if curvature + K2 * path angle stays a turn of
// 3.6 m/s2 (comma's limit with the road's average roll), and from message to message no more than BluePilot's 0.0561 rad. A path angle like
// that is shown to BluePilot's check, which stays as it is and still decides everything else, as its 0.25. Anything else goes there as it
// is and is refused.
#define FORD_STARVIEW_ANGLE_ZERO 1000        // raw, 0.0005 rad a unit
#define FORD_STARVIEW_ANGLE_LIBRARY 500      // 0.25 rad
#define FORD_STARVIEW_ANGLE_MAX 1000         // 0.5 rad
#define FORD_STARVIEW_ANGLE_STEP 113         // 0.0561 rad and one unit, as BluePilot's up to 10 m/s
#define FORD_STARVIEW_ANGLE_REFUSED 2047U    // past every limit
#define FORD_STARVIEW_TOWN_SPEED 10.0f       // m/s
#define FORD_STARVIEW_CURVATURE_UNIT 0.00002f  // 1/m
#define FORD_STARVIEW_K2_UNIT 0.000025f      // 1/m a unit of path angle: 0.05 1/m per rad, the table's largest K2 at the 85 m it looks ahead at least
#define FORD_STARVIEW_LATERAL_ACCEL 3.6f     // m/s2

static int ford_starview_angle_last = 0;
static bool ford_starview_angle_wide = false;  // the last one was more than 0.25 rad and taken here

static bool ford_starview_angle_in_town(int curvature, int angle) {
  const float speed = SAFETY_MAX((float)vehicle_speed.max / VEHICLE_SPEED_FACTOR, 1.0f);
  const float turn = ((float)curvature * FORD_STARVIEW_CURVATURE_UNIT) + ((float)angle * FORD_STARVIEW_K2_UNIT);
  return ford_starview_no_camera && (speed <= FORD_STARVIEW_TOWN_SPEED) && (SAFETY_ABS(angle) <= FORD_STARVIEW_ANGLE_MAX) &&
         ((SAFETY_ABS(turn) * speed * speed) <= FORD_STARVIEW_LATERAL_ACCEL);
}

// what BluePilot's check is shown as the path angle. curvature_mode: asked to steer, with BluePilot's curvature
static unsigned int ford_starview_path_angle(unsigned int raw_curvature, unsigned int raw_path_angle, bool curvature_mode) {
  const int angle = (int)raw_path_angle - FORD_STARVIEW_ANGLE_ZERO;
  const int step = angle - ford_starview_angle_last;
  const bool at_once = SAFETY_ABS(step) > FORD_STARVIEW_ANGLE_STEP;
  const bool was_wide = ford_starview_angle_wide;
  unsigned int shown = raw_path_angle;
  if (!curvature_mode) {
    ford_starview_angle_last = 0;
  } else if (at_once) {
    // asking again and again for the same jump gets there no sooner than going there step by step
    ford_starview_angle_last += (step > 0) ? FORD_STARVIEW_ANGLE_STEP : -FORD_STARVIEW_ANGLE_STEP;
  } else {
    ford_starview_angle_last = angle;
  }
  ford_starview_angle_wide = curvature_mode && (SAFETY_ABS(angle) > FORD_STARVIEW_ANGLE_LIBRARY) && !at_once &&
                             ford_starview_angle_in_town((int)raw_curvature - 1000, angle);
  if (ford_starview_angle_wide) {
    shown = (unsigned int)(FORD_STARVIEW_ANGLE_ZERO + ((angle > 0) ? FORD_STARVIEW_ANGLE_LIBRARY : -FORD_STARVIEW_ANGLE_LIBRARY));
  } else if (curvature_mode && was_wide && at_once) {
    shown = FORD_STARVIEW_ANGLE_REFUSED;  // its own check counts from the 0.25 it was shown and could take it
  } else {
    // as it is
  }
  return shown;
}

static void ford_starview_reset(void) {
  ford_starview_angle_last = 0;
  ford_starview_angle_wide = false;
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
