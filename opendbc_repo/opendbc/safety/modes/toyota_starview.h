#pragma once

// StarView (fork patches 46-49, 53, 97; CLAUDE.md "Fork history" 29, 33 and 57), kept out of toyota.h so a sync meets only
// the few lines in toyota_tx_hook that use these. The 4th-gen Sienna's Main Body module refuses the KWP door command
// (7F 30 11) and takes the UDS active test instead - extended session, 2F 2810 (lock) / 2F 2811 (unlock) on, then back
// to the module; the answer-back is the module's own wireless buzzer (2F 284A) or the horn (2F 2802). Exact frames
// only, sub-address 0x40 (Main Body), on 0x750 bus 0.
// Macros, not functions: toyota_tx_hook then compiles to exactly the code it did when these lists were written in it,
// so the panda image built from this source equals the one driven on the car (CLAUDE.md "Panda firmware").

// The frames that start something: allowed behind upstream's stationary gate, like its own body commands.
#define TOYOTA_STARVIEW_DOOR_START(payload) \
  (((payload) == 0x0000000003100240ULL) ||   /* 40 02 10 03: extended session */ \
   ((payload) == 0x80010310282F0640ULL) ||   /* 40 06 2F 28 10 03 01 80: lock on */ \
   ((payload) == 0x80010311282F0640ULL) ||   /* 40 06 2F 28 11 03 01 80: unlock on */ \
   ((payload) == 0x8001034A282F0640ULL) ||   /* 40 06 2F 28 4A 03 01 80: wireless buzzer on */ \
   ((payload) == 0x80010302282F0640ULL))     /* 40 06 2F 28 02 03 01 80: horn on */

// The wipers (fork patch 97): the same module's front wiper Lo / Hi and rear wiper outputs, each turned on briefly
// for one wipe (the motor finishes it and parks the blade by itself), and the extended session they need. They help
// the driver see and touch nothing that drives the car, so they're allowed moving or not, whenever the relay is fine;
// the door, horn and buzzer outputs stay behind the stationary gate.
#define TOYOTA_STARVIEW_WIPER(payload) \
  (((payload) == 0x0000000003100240ULL) ||   /* 40 02 10 03: extended session */ \
   ((payload) == 0x80010362282F0640ULL) ||   /* 40 06 2F 28 62 03 01 80: front wiper Lo on */ \
   ((payload) == 0x80010363282F0640ULL) ||   /* 40 06 2F 28 63 03 01 80: front wiper Hi on */ \
   ((payload) == 0x80010367282F0640ULL))     /* 40 06 2F 28 67 03 01 80: rear wiper on */

// Handing control back (or reading a lock state) can only make things safer: allowed whenever the relay is fine,
// moving or not.
#define TOYOTA_STARVIEW_DOOR_RETURN(payload) \
  (((payload) == 0x00800010282F0540ULL) ||  /* 40 05 2F 28 10 00 80: lock back to the module */ \
   ((payload) == 0x00800011282F0540ULL) ||  /* 40 05 2F 28 11 00 80: unlock back to the module */ \
   ((payload) == 0x0080004A282F0540ULL) ||  /* 40 05 2F 28 4A 00 80: buzzer back to the module */ \
   ((payload) == 0x00800002282F0540ULL) ||  /* 40 05 2F 28 02 00 80: horn back to the module */ \
   ((payload) == 0x00800062282F0540ULL) ||  /* 40 05 2F 28 62 00 80: front wiper Lo back to the module */ \
   ((payload) == 0x00800063282F0540ULL) ||  /* 40 05 2F 28 63 00 80: front wiper Hi back to the module */ \
   ((payload) == 0x00800067282F0540ULL) ||  /* 40 05 2F 28 67 00 80: rear wiper back to the module */ \
   ((payload) == 0x0000000001100240ULL) ||  /* 40 02 10 01: default session */ \
   ((payload) == 0x00000000003E0240ULL) ||  /* 40 02 3E 00: tester present */ \
   /* StarLock's real lock state - read only (40 03 22 10 xx): driver, passenger, sliding doors, back door */ \
   ((payload) == 0x0000001A10220340ULL) || ((payload) == 0x0000001910220340ULL) || \
   ((payload) == 0x0000001B10220340ULL) || ((payload) == 0x0000001C10220340ULL) || \
   ((payload) == 0x0000001E10220340ULL))

// The wiper stalk's position (fork patch 128): the 4th-gen Sienna's steering angle sensor (0x7B3) answers UDS 22 1001 with
// it, in two frames. Exactly the read and the "go on" after its first frame (flow control), both only ever read: allowed
// whenever the relay is fine, moving or not, like the lock-state reads. Only the SecOC Toyotas' lists carry the address.
#define TOYOTA_STARVIEW_STALK_TX_MSGS \
  {0x7B3, 0, 8, .check_relay = false},
#define TOYOTA_STARVIEW_STALK(payload) \
  (((payload) == 0x0000000001102203ULL) ||  /* 03 22 10 01: read 1001 */ \
   ((payload) == 0x0000000000000030ULL))    /* 30 00 00: send the rest */

// The 4th-gen Sienna's EPS (8965B4509100) was flashed with both LKA caps raised from 1500, to 2000 and then to 2250
// (Dec 13, 2026); its over-limit fault still fires, at 2250. The panda can't tell the Sienna from the other SecOC
// Toyotas (RAV4 Prime, Yaris) by the safety param, and a new alternative-experience bit would end Always On Lateral
// (toyota_aol.h wants exactly 32), so this ceiling is every SecOC Toyota's with the usual EPS factor 73 - in this
// firmware, which only this fork builds. openpilot itself (opendbc/car/toyota/starview_eps.py) goes above 1500 only on
// the 4th-gen Sienna, by the owner's setting; an EPS that takes less still faults just above its own cap, and
// starview_eps then steps back (to 2000, or 1500). The rate down and the 350 allowance over the EPS's own measured
// torque are unchanged; the rate up only at low speed (below).
#define TOYOTA_STARVIEW_MAX_TORQUE(stock) ((safety_setup.toyota_secoc && (safety_setup.toyota_dbc_eps_torque_factor == 73)) ? 2250 : (stock))

// The force may build faster at low speed (fork patch 126, Dec 24; the owner's choice, his switch in openpilot, off by
// default): 25 a frame instead of 15 - what the rate down already is - and 750 instead of 450 in 250 ms (25 x 25 plus
// the same 20 %), for the same SecOC Toyotas and only while the panda's own wheel speeds (the highest of the last six)
// are at or under 12.5 m/s, 28 mph. openpilot (opendbc/car/toyota/starview_ramp.py) uses it on the 4th-gen Sienna only,
// up to 20 mph, and is back at 15 by 25 mph, so it never meets this edge.
#define TOYOTA_STARVIEW_SLOW() \
  (safety_setup.toyota_secoc && (safety_setup.toyota_dbc_eps_torque_factor == 73) && (vehicle_speed.max <= (int)(12.5 * VEHICLE_SPEED_FACTOR)))
#define TOYOTA_STARVIEW_RATE_UP(stock) (TOYOTA_STARVIEW_SLOW() ? 25 : (stock))
#define TOYOTA_STARVIEW_RT_DELTA(stock) (TOYOTA_STARVIEW_SLOW() ? 750 : (stock))
