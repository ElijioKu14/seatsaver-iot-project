// Detection log for room tests (LOG_DETECTIONS 1 in config.h). Once per camera frame, one CSV line per
// tracked person and per belonging, read by scripts/serial_monitor.py into tests/logs/tracks-*.csv and
// objects-*.csv, then summarised by scripts/summarize_tracks.py. Nothing about a person's look is logged:
// only an anonymous track number, the table zone and a position on the picture.
//
//   LOG,<ms>,<track id>,<zone or ->,<x>,<y>,<hits>          person track (x, y = anchor point, 0..1)
//   OBJ,<ms>,<class>,<score>,<zone or ->,<x>,<y>             bag / laptop detection (class: backpack...)
#pragma once
#include "seat_logic.h"

namespace seat {

inline const char *className(int cls) {
    switch (cls) {
        case BACKPACK: return "backpack";
        case HANDBAG: return "handbag";
        case SUITCASE: return "suitcase";
        case LAPTOP: return "laptop";
        default: return "other";
    }
}

template <class Out>
void logDetections(Out &out, const SeatLogic &logic, const std::vector<Detection> &dets, uint32_t now) {
    for (size_t i = 0; i < logic.tracks.size(); i++) {
        const Track &t = logic.tracks[i];
        if (t.lastSeenMs != now) continue;  // only tracks seen in this frame
        Point a = anchor(t.box);
        out.print("LOG,"); out.print((unsigned long)now); out.print(","); out.print((unsigned long)t.id); out.print(",");
        out.print(t.zone >= 0 ? logic.zones[t.zone].id : "-"); out.print(",");
        out.print(a.x, 3); out.print(","); out.print(a.y, 3); out.print(","); out.println((unsigned long)t.hits);
    }
    for (size_t i = 0; i < dets.size(); i++) {
        const Detection &d = dets[i];
        if (!isBelonging(d.cls)) continue;
        Point a = anchor(d.box);
        int z = logic.zoneOf(a);
        out.print("OBJ,"); out.print((unsigned long)now); out.print(","); out.print(className(d.cls)); out.print(",");
        out.print((unsigned long)d.score); out.print(","); out.print(z >= 0 ? logic.zones[z].id : "-"); out.print(",");
        out.print(a.x, 3); out.print(","); out.println(a.y, 3);
    }
}

}  // namespace seat
