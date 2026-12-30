#pragma once

#include "opendbc/safety/can.h"
#include "opendbc/safety/helpers.h"

// StarView (branch ford-interceptor, patch F7), kept out of ignition.h so a sync meets only a few lines there. Only in
// StarPilot's "can_ignition_only" images, which don't look at the harness's ignition wire: the owner's Interceptor has
// that wire on steady power, so the comma never saw the car turn off. The Ford says it itself: Ignition_Status in
// BodyInfo_3_FD1, twice a second (never more than 0.51 s apart in his 17 minute drive), 1 off, 2 accessory, 4 run, 8 start.
#define FORD_STARVIEW_KEY 0x3B3U    // BodyInfo_3_FD1
#define FORD_STARVIEW_SPEED 0x415U  // BrakeSysFeatures, 50 times a second

// true = `on` is fresh. Turned off, it counts at once. With the key on, the speed message keeps it on too, so a missing key
// message alone never ends a drive: that takes the car saying so, or its bus going quiet (3 s, ignition.h's own rule).
static bool ford_starview_key(const CANPacket_t *msg, bool *on) {
  bool fresh = false;
  if (msg_matches(msg, FORD_STARVIEW_KEY, 0U, 8U)) {
    const uint8_t key = msg->data[0] >> 4;
    if ((key == 1U) || (key == 2U) || (key == 4U) || (key == 8U)) {  // 0 unknown, 15 invalid: as it was
      *on = (key == 4U) || (key == 8U);
      fresh = true;
    }
  } else if (msg_matches(msg, FORD_STARVIEW_SPEED, 0U, 8U)) {
    fresh = *on;
  } else {
  }
  return fresh;
}
