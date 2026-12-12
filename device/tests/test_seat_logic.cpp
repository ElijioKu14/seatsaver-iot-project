// Unit tests for seat_logic.h, run on a PC:  g++ -std=c++17 -O1 -I../seatsaver_cam test_seat_logic.cpp && ./a.out
#include <cstdio>
#include <cstring>
#include <string>

#include "seat_logic.h"

using namespace seat;

static int failures = 0, checks = 0;
#define CHECK(cond, msg) do { checks++; if (!(cond)) { failures++; std::printf("  FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

static Zone rect(const char *id, float x0, float y0, float x1, float y1) {
    Zone z; std::strncpy(z.id, id, sizeof(z.id) - 1); z.id[sizeof(z.id) - 1] = 0;
    z.poly = {{x0, y0}, {x1, y0}, {x1, y1}, {x0, y1}};
    return z;
}

// Four tables in a 2x2 grid, like test-room/zones.json.
static SeatLogic make() {
    SeatLogic s;
    s.setZones({rect("T1", 0.03f, 0.07f, 0.47f, 0.48f), rect("T2", 0.53f, 0.07f, 0.97f, 0.48f),
                rect("T3", 0.03f, 0.52f, 0.47f, 0.96f), rect("T4", 0.53f, 0.52f, 0.97f, 0.96f)});
    return s;
}

static Detection person(float cx, float cy, int score = 80) { return {PERSON, score, {cx - 0.06f, cy - 0.25f, cx + 0.06f, cy + 0.08f}}; }
static Detection bag(float cx, float cy, int cls = BACKPACK) { return {cls, 70, {cx - 0.03f, cy - 0.03f, cx + 0.03f, cy + 0.03f}}; }

// Run frames at 10 fps from t0 to t1 (ms) with the same detections; collect changes.
static std::vector<Change> run(SeatLogic &s, uint32_t &t, uint32_t untilMs, const std::vector<Detection> &d) {
    std::vector<Change> all;
    for (; t < untilMs; t += 100) {
        auto c = s.update(d, t);
        all.insert(all.end(), c.begin(), c.end());
    }
    return all;
}

static State st(SeatLogic &s, int z) { return s.tables[z].state; }

int main() {
    std::printf("seat_logic tests\n");
    {
        std::printf("- point in polygon and zones\n");
        SeatLogic s = make();
        CHECK(s.zoneOf({0.2f, 0.3f}) == 0, "T1 contains its centre");
        CHECK(s.zoneOf({0.8f, 0.8f}) == 3, "T4 contains its centre");
        CHECK(s.zoneOf({0.5f, 0.5f}) == -1, "aisle is no table");
    }
    {
        std::printf("- sit down: occupied after 5 s, stable ID while moving\n");
        SeatLogic s = make(); uint32_t t = 1000;
        run(s, t, 5500, {person(0.2f, 0.25f)});
        CHECK(st(s, 0) == FREE, "not yet occupied after 4.5 s");
        run(s, t, 6200, {person(0.2f, 0.25f)});
        CHECK(st(s, 0) == OCCUPIED, "occupied after 5 s");
        uint32_t id = s.tracks[0].id;
        for (int i = 0; i < 20; i++) { s.update({person(0.2f + i * 0.004f, 0.25f)}, t); t += 100; }
        CHECK(s.tracks.size() == 1 && s.tracks[0].id == id, "same anonymous ID after small movements");
    }
    {
        std::printf("- short detection drop-outs don't change the state\n");
        SeatLogic s = make(); uint32_t t = 0;
        run(s, t, 7000, {person(0.2f, 0.25f)});
        auto c1 = run(s, t, 6000, {});          // 1 s with no detection
        auto c2 = run(s, t, 9000, {person(0.2f, 0.25f)});
        CHECK(c1.empty() && c2.empty() && st(s, 0) == OCCUPIED, "flicker ignored");
    }
    {
        std::printf("- leave with everything: away at 30 s, released after 5 min, free 10 s later\n");
        SeatLogic s = make(); uint32_t t = 0;
        run(s, t, 7000, {person(0.8f, 0.25f), bag(0.8f, 0.4f, LAPTOP)});
        CHECK(st(s, 1) == OCCUPIED, "T2 occupied");
        uint32_t left = t;
        run(s, t, left + 29000, {});
        CHECK(st(s, 1) == OCCUPIED, "still occupied at 29 s");
        run(s, t, left + 31000, {});
        CHECK(st(s, 1) == AWAY, "away after 30 s");
        run(s, t, left + 30000 + 299000, {});
        CHECK(st(s, 1) == AWAY, "still away before 5 min");
        run(s, t, left + 30000 + 301000, {});
        CHECK(st(s, 1) == ABANDONED, "released after 5 min with no belongings");
        run(s, t, t + 11000, {});
        CHECK(st(s, 1) == FREE, "free once released and empty");
    }
    {
        std::printf("- restroom break: bag stays, back after 4 min -> occupied, never released\n");
        SeatLogic s = make(); uint32_t t = 0;
        run(s, t, 7000, {person(0.2f, 0.75f), bag(0.25f, 0.85f)});
        uint32_t out = t;
        auto c = run(s, t, out + 240000, {bag(0.25f, 0.85f)});
        CHECK(st(s, 2) == AWAY, "away while gone");
        c = run(s, t, t + 6000, {person(0.2f, 0.75f), bag(0.25f, 0.85f)});
        CHECK(st(s, 2) == OCCUPIED, "occupied again on return");
        bool abandoned = false;
        for (auto &x : c) abandoned |= x.to == ABANDONED;
        CHECK(!abandoned, "never abandoned");
    }
    {
        std::printf("- bag left 10 min with nobody -> abandoned (items left), stays until bag removed\n");
        SeatLogic s = make(); uint32_t t = 0;
        run(s, t, 7000, {person(0.2f, 0.75f), bag(0.25f, 0.85f)});
        run(s, t, t + 30000 + 600500, {bag(0.25f, 0.85f)});
        CHECK(st(s, 2) == ABANDONED && s.tables[2].objects, "abandoned with items");
        run(s, t, t + 60000, {bag(0.25f, 0.85f)});
        CHECK(st(s, 2) == ABANDONED, "stays abandoned while the bag is there");
        run(s, t, t + 12000, {});
        CHECK(st(s, 2) == FREE, "free after staff removes the bag");
    }
    {
        std::printf("- seat 'saved' with only a bag (nobody sat) -> away after 30 s, free if bag removed\n");
        SeatLogic s = make(); uint32_t t = 0;
        run(s, t, 29000, {bag(0.8f, 0.8f)});
        CHECK(st(s, 3) == FREE, "free before 30 s");
        run(s, t, 31500, {bag(0.8f, 0.8f)});
        CHECK(st(s, 3) == AWAY, "bag-only seat counts as away");
        run(s, t, t + 11000, {});
        CHECK(st(s, 3) == FREE, "free again when the bag is taken");
    }
    {
        std::printf("- group of 3 at one table and people at two tables get separate IDs\n");
        SeatLogic s = make(); uint32_t t = 0;
        run(s, t, 7000, {person(0.65f, 0.7f), person(0.8f, 0.72f), person(0.92f, 0.75f), person(0.2f, 0.25f)});
        CHECK(s.tables[3].people == 3, "3 people counted at T4");
        CHECK(st(s, 3) == OCCUPIED && st(s, 0) == OCCUPIED, "both tables occupied");
        CHECK(s.confirmedTracks() == 4, "4 distinct IDs");
    }
    {
        std::printf("- someone walks past a free table for 3 s: stays free\n");
        SeatLogic s = make(); uint32_t t = 0;
        auto c = run(s, t, 3000, {person(0.2f, 0.25f)});
        c = run(s, t, 20000, {});
        CHECK(c.empty() && st(s, 0) == FREE, "walk-past ignored");
    }
    {
        std::printf("- weak detections are ignored\n");
        SeatLogic s = make(); uint32_t t = 0;
        run(s, t, 10000, {person(0.2f, 0.25f, 30)});
        CHECK(st(s, 0) == FREE, "score 30 person ignored");
    }
    {
        std::printf("- table zones from the server (room setup)\n");
        int v = 0;
        std::vector<Zone> z;
        bool ok = parseZonesText("v 7\nT1 4 0.0500 0.3000 0.3500 0.3000 0.3500 0.7000 0.0500 0.7000\r\nT12 3 0.4 0.3 0.7 0.3 0.7 0.7\n", v, z);
        CHECK(ok && v == 7 && z.size() == 2, "2 zones, version 7");
        CHECK(std::strcmp(z[1].id, "T12") == 0 && z[1].poly.size() == 3, "ids and corners read");
        CHECK(z[0].contains(Point{0.2f, 0.5f}) && !z[0].contains(Point{0.5f, 0.5f}), "polygon usable");
        CHECK(!parseZonesText("v 2\nT1 4 0.1 0.1 0.2\n", v, z), "truncated line rejected");
        CHECK(!parseZonesText("T1 3 0.1 0.1 0.2 0.1 0.2 0.2\n", v, z), "missing version rejected");
        CHECK(!parseZonesText("v 2\nT1 3 0.1 0.1 1.5 0.1 0.2 0.2\n", v, z), "outside picture rejected");
        CHECK(parseZonesText("v 3\n", v, z) && z.empty(), "empty layout parses");
        SeatLogic s; s.setZones(z);
        CHECK(s.update({}, 1000).empty(), "no zones: no crash");
    }
    std::printf("%d/%d checks passed\n", checks - failures, checks);
    return failures ? 1 : 0;
}
