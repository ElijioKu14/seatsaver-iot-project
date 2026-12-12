// seat_logic.h — SeatSaver seat logic, independent of the Arduino/Ameba libraries.
//
// Input every frame: a list of detections (class, score, box in 0..1 coordinates) and the time in ms.
// It keeps anonymous person IDs (IoU tracker), maps people and belongings to table zones, and runs
// the seat state machine: FREE -> OCCUPIED -> AWAY -> ABANDONED -> FREE.
// The same file is compiled for the AMB82-mini and for the PC unit tests (device/tests).
#pragma once

#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <vector>

namespace seat {

// COCO class indices used by the default YOLO models on the AMB82-mini.
enum CocoClass { PERSON = 0, BACKPACK = 24, HANDBAG = 26, SUITCASE = 28, LAPTOP = 63 };

inline bool isBelonging(int cls) { return cls == BACKPACK || cls == HANDBAG || cls == SUITCASE || cls == LAPTOP; }

struct Box {
    float x0, y0, x1, y1;  // 0..1, x0 < x1, y0 < y1
    float w() const { return x1 - x0; }
    float h() const { return y1 - y0; }
    float area() const { return w() > 0 && h() > 0 ? w() * h() : 0; }
};

inline float iou(const Box &a, const Box &b) {
    float ix0 = a.x0 > b.x0 ? a.x0 : b.x0, iy0 = a.y0 > b.y0 ? a.y0 : b.y0;
    float ix1 = a.x1 < b.x1 ? a.x1 : b.x1, iy1 = a.y1 < b.y1 ? a.y1 : b.y1;
    float iw = ix1 - ix0, ih = iy1 - iy0;
    if (iw <= 0 || ih <= 0) return 0;
    float inter = iw * ih;
    return inter / (a.area() + b.area() - inter);
}

struct Detection {
    int cls;
    int score;  // 0..100
    Box box;
};

struct Point { float x, y; };

// The point used to decide which table a person or object belongs to: lower-middle of the box
// (a seated person's body/lap, a bag on a chair). Works for an overhead, tilted camera.
inline Point anchor(const Box &b) { return Point{(b.x0 + b.x1) * 0.5f, b.y0 + 0.75f * b.h()}; }

struct Zone {
    char id[8];
    std::vector<Point> poly;  // 0..1 coordinates, any simple polygon
    bool contains(Point p) const {
        bool inside = false;
        size_t n = poly.size();
        for (size_t i = 0, j = n - 1; i < n; j = i++) {
            const Point &a = poly[i], &b = poly[j];
            if (((a.y > p.y) != (b.y > p.y)) && (p.x < (b.x - a.x) * (p.y - a.y) / (b.y - a.y) + a.x)) inside = !inside;
        }
        return inside;
    }
};

struct Track {
    uint32_t id;
    Box box;
    uint32_t lastSeenMs;
    uint32_t firstSeenMs;
    uint16_t hits;
    int zone;  // -1 = none
    bool confirmed() const { return hits >= 2; }
};

struct Config {
    int minPersonScore = 45;        // ignore weaker person detections
    int minObjectScore = 35;
    float matchIou = 0.25f;         // IoU needed to keep the same ID
    uint32_t trackTimeoutMs = 2500; // drop a track not seen for this long
    uint32_t occupyConfirmMs = 5000;    // person present this long -> OCCUPIED (5 s: tuned in sim_sweep)
    uint32_t awayAfterMs = 30000;       // no person this long -> AWAY
    uint32_t abandonAfterMs = 600000;   // AWAY this long -> ABANDONED (10 min)
    uint32_t leaveNoItemsMs = 300000;   // AWAY with no belongings this long -> ABANDONED (5 min)
    uint32_t clearAfterMs = 10000;      // ABANDONED with nothing left this long -> FREE
    uint32_t presenceHoldMs = 1500;     // bridge short detection drop-outs
};

enum State : uint8_t { FREE = 0, OCCUPIED = 1, AWAY = 2, ABANDONED = 3 };

inline const char *stateName(State s) {
    switch (s) {
        case FREE: return "free";
        case OCCUPIED: return "occupied";
        case AWAY: return "away";
        case ABANDONED: return "abandoned";
    }
    return "free";
}

struct TableState {
    State state = FREE;
    uint32_t stateSinceMs = 0;
    uint32_t personSinceMs = 0;     // start of continuous presence (0 = none)
    uint32_t personLastMs = 0;      // last frame a person was seen
    uint32_t emptySinceMs = 0;      // start of continuous absence
    uint32_t objectsLastMs = 0;
    uint8_t people = 0;
    bool objects = false;
    bool hadPerson = false;         // seen anyone since last FREE
};

struct Change {
    int table;
    State from, to;
    uint8_t people;
    bool objects;
    uint32_t atMs;
};

// Parse the server's table zones (GET /api/device/zones.txt):
//   v <version>
//   <id> <corners> x y x y ...      (one line per table, coordinates 0..1)
// Returns false (and leaves `out` unusable) if the text is malformed.
inline bool parseZonesText(const char *s, int &version, std::vector<Zone> &out) {
    out.clear();
    version = -1;
    const char *p = s;
    while (*p) {
        while (*p == ' ' || *p == '\r' || *p == '\n' || *p == '\t') p++;
        if (!*p) break;
        if (p[0] == 'v' && p[1] == ' ') {
            char *e;
            long v = strtol(p + 2, &e, 10);
            if (e == p + 2) return false;
            version = (int)v;
            p = e;
            continue;
        }
        Zone z;
        memset(z.id, 0, sizeof(z.id));
        size_t k = 0;
        while (*p && *p != ' ' && *p != '\n' && *p != '\r') {
            if (k < sizeof(z.id) - 1) z.id[k++] = *p;
            p++;
        }
        char *e;
        long n = strtol(p, &e, 10);
        if (e == p || n < 3 || n > 16) return false;
        p = e;
        for (long i = 0; i < n; i++) {
            char *e1, *e2;
            float x = strtof(p, &e1);
            if (e1 == p) return false;
            float y = strtof(e1, &e2);
            if (e2 == e1) return false;
            p = e2;
            if (x < 0 || x > 1 || y < 0 || y > 1) return false;
            z.poly.push_back(Point{x, y});
        }
        out.push_back(z);
        if (out.size() > 32) return false;
    }
    return version >= 0;
}

class SeatLogic {
public:
    std::vector<Zone> zones;
    std::vector<TableState> tables;
    std::vector<Track> tracks;
    Config cfg;
    uint32_t nextId = 1;

    void setZones(const std::vector<Zone> &z) {
        zones = z;
        tables.assign(z.size(), TableState());
    }

    // Process one frame. Returns the state changes it caused (usually none).
    std::vector<Change> update(const std::vector<Detection> &dets, uint32_t nowMs) {
        updateTracks(dets, nowMs);
        std::vector<uint8_t> people(zones.size(), 0);
        std::vector<bool> objects(zones.size(), false);
        for (size_t i = 0; i < tracks.size(); i++) {
            Track &t = tracks[i];
            t.zone = zoneOf(anchor(t.box));
            if (t.confirmed() && t.lastSeenMs == nowMs && t.zone >= 0) people[t.zone]++;
        }
        for (size_t i = 0; i < dets.size(); i++) {
            const Detection &d = dets[i];
            if (!isBelonging(d.cls) || d.score < cfg.minObjectScore) continue;
            int z = zoneOf(anchor(d.box));
            if (z >= 0) objects[z] = true;
        }
        std::vector<Change> out;
        for (size_t z = 0; z < zones.size(); z++) step((int)z, people[z], objects[z], nowMs, out);
        return out;
    }

    int zoneOf(Point p) const {
        for (size_t i = 0; i < zones.size(); i++)
            if (zones[i].contains(p)) return (int)i;
        return -1;
    }

    size_t confirmedTracks() const {
        size_t n = 0;
        for (size_t i = 0; i < tracks.size(); i++) n += tracks[i].confirmed();
        return n;
    }

private:
    void updateTracks(const std::vector<Detection> &dets, uint32_t nowMs) {
        std::vector<bool> used(dets.size(), false);
        // Greedy matching: best IoU pair first.
        while (true) {
            float best = cfg.matchIou;
            int bt = -1, bd = -1;
            for (size_t t = 0; t < tracks.size(); t++) {
                if (tracks[t].lastSeenMs == nowMs) continue;
                for (size_t d = 0; d < dets.size(); d++) {
                    if (used[d] || dets[d].cls != PERSON || dets[d].score < cfg.minPersonScore) continue;
                    float v = iou(tracks[t].box, dets[d].box);
                    if (v > best) { best = v; bt = (int)t; bd = (int)d; }
                }
            }
            if (bt < 0) break;
            Track &t = tracks[bt];
            t.box = dets[bd].box;
            t.lastSeenMs = nowMs;
            if (t.hits < 65535) t.hits++;
            used[bd] = true;
        }
        for (size_t d = 0; d < dets.size(); d++) {
            if (used[d] || dets[d].cls != PERSON || dets[d].score < cfg.minPersonScore) continue;
            Track t;
            t.id = nextId++;
            t.box = dets[d].box;
            t.lastSeenMs = t.firstSeenMs = nowMs;
            t.hits = 1;
            t.zone = -1;
            tracks.push_back(t);
        }
        for (size_t i = 0; i < tracks.size();) {
            if (nowMs - tracks[i].lastSeenMs > cfg.trackTimeoutMs) tracks.erase(tracks.begin() + i);
            else i++;
        }
    }

    void setState(int z, State s, uint32_t nowMs, std::vector<Change> &out) {
        TableState &t = tables[z];
        if (t.state == s) return;
        Change c = {z, t.state, s, t.people, t.objects, nowMs};
        t.state = s;
        t.stateSinceMs = nowMs;
        if (s == FREE) t.hadPerson = false;
        out.push_back(c);
    }

    void step(int z, uint8_t people, bool objects, uint32_t nowMs, std::vector<Change> &out) {
        TableState &t = tables[z];
        if (people > 0) {
            if (t.personSinceMs == 0 || nowMs - t.personLastMs > cfg.presenceHoldMs) t.personSinceMs = nowMs;
            t.personLastMs = nowMs;
            t.emptySinceMs = 0;
        } else if (t.personLastMs == 0 || nowMs - t.personLastMs > cfg.presenceHoldMs) {
            t.personSinceMs = 0;
            if (t.emptySinceMs == 0) t.emptySinceMs = t.personLastMs ? t.personLastMs : nowMs;
        }
        if (objects) t.objectsLastMs = nowMs;
        bool objectsNow = t.objectsLastMs && nowMs - t.objectsLastMs <= cfg.presenceHoldMs;
        t.objects = objectsNow;
        if (people > 0 || nowMs - t.personLastMs > cfg.presenceHoldMs) t.people = people;

        bool present = t.personSinceMs != 0;
        bool confirmedPresent = present && nowMs - t.personSinceMs >= cfg.occupyConfirmMs;
        uint32_t emptyFor = (!present && t.emptySinceMs) ? nowMs - t.emptySinceMs : 0;

        switch (t.state) {
            case FREE:
                if (confirmedPresent) { t.hadPerson = true; setState(z, OCCUPIED, nowMs, out); }
                // A bag or laptop "saving" an empty seat counts as away (seat hogging).
                else if (!present && objectsNow && nowMs - firstObjectMs(t, nowMs) >= cfg.awayAfterMs)
                    setState(z, AWAY, nowMs, out);
                break;
            case OCCUPIED:
                if (emptyFor >= cfg.awayAfterMs) setState(z, AWAY, nowMs, out);
                break;
            case AWAY:
                if (confirmedPresent) setState(z, OCCUPIED, nowMs, out);
                else if (nowMs - t.stateSinceMs >= cfg.abandonAfterMs) setState(z, ABANDONED, nowMs, out);
                else if (t.hadPerson && !objectsNow && nowMs - t.stateSinceMs >= cfg.leaveNoItemsMs &&
                         (t.objectsLastMs == 0 || nowMs - t.objectsLastMs >= cfg.leaveNoItemsMs))
                    setState(z, ABANDONED, nowMs, out);  // left and took everything
                else if (!t.hadPerson && !objectsNow && nowMs - t.objectsLastMs >= cfg.clearAfterMs)
                    setState(z, FREE, nowMs, out);  // the "saving" bag was removed
                break;
            case ABANDONED:
                if (confirmedPresent) { t.hadPerson = true; setState(z, OCCUPIED, nowMs, out); }
                else if (!objectsNow && nowMs - t.objectsLastMs >= cfg.clearAfterMs &&
                         nowMs - t.stateSinceMs >= cfg.clearAfterMs)
                    setState(z, FREE, nowMs, out);
                break;
        }
        objectStreak(t, objectsNow, nowMs);
    }

    // Tracks how long belongings have been continuously visible on a FREE table.
    std::vector<uint32_t> objStart;
    uint32_t firstObjectMs(TableState &t, uint32_t nowMs) {
        size_t z = &t - &tables[0];
        if (objStart.size() != tables.size()) objStart.assign(tables.size(), 0);
        return objStart[z] ? objStart[z] : nowMs;
    }
    void objectStreak(TableState &t, bool objectsNow, uint32_t nowMs) {
        size_t z = &t - &tables[0];
        if (objStart.size() != tables.size()) objStart.assign(tables.size(), 0);
        if (objectsNow) { if (!objStart[z]) objStart[z] = nowMs; }
        else objStart[z] = 0;
    }
};

}  // namespace seat
