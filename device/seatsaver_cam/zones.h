// zones.h — GENERATED from test-room/zones.json by scripts/gen_zones_h.py. Do not edit by hand.
#pragma once
#include "seat_logic.h"

#define ZONES_VERSION 2   // the board fetches newer layouts from the server

inline std::vector<seat::Zone> buildZones() {
    std::vector<seat::Zone> zones;   // empty until Room setup has scanned the room
    return zones;
}
