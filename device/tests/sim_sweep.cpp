// Tuning sweeps for seat_logic.h: how the timer settings trade speed against mistakes.
//   g++ -std=c++17 -O2 -I../seatsaver_cam sim_sweep.cpp -o sweep && ./sweep > ../../tests/sim_sweep.json
//
// Sweep A (LEAVE_NO_ITEMS_MS): a customer steps out WITHOUT belongings for a random 1-10 min
//   (phone call, restroom, counter) -> % wrongly released; and a customer who really left
//   -> minutes until the table is released.
// Sweep B (OCCUPY_CONFIRM_MS): someone walks past a free table (1-4 s in its zone)
//   -> % shown as occupied by mistake; and a customer who sits down -> seconds until "occupied".
// Detections are noisy: 15% missed person boxes, burst drop-outs, box jitter.
#include <cstdio>
#include <cstring>
#include <random>
#include <vector>

#include "seat_logic.h"

using namespace seat;

static Zone rect(const char *id, float x0, float y0, float x1, float y1) {
    Zone z; memset(z.id, 0, sizeof(z.id)); strncpy(z.id, id, sizeof(z.id) - 1);
    z.poly = {{x0, y0}, {x1, y0}, {x1, y1}, {x0, y1}}; return z;
}

struct Noise {
    std::mt19937 rng;
    std::uniform_real_distribution<float> U{0, 1};
    std::normal_distribution<float> J{0, 0.006f};
    bool burst = false;
    explicit Noise(int seed) : rng(seed) {}
    std::vector<Detection> frame(bool person, float cx = 0.2f, float cy = 0.25f) {
        std::vector<Detection> d;
        if (U(rng) < 0.02f) burst = !burst;
        if (person && U(rng) >= 0.15f && !(burst && U(rng) < 0.7f)) {
            float x = cx + J(rng), y = cy + J(rng);
            d.push_back({PERSON, 60 + (int)(U(rng) * 35), {x - 0.06f, y - 0.2f, x + 0.06f, y + 0.1f}});
        }
        return d;
    }
};

static SeatLogic make(const Config &c) {
    SeatLogic s; s.cfg = c;
    s.setZones({rect("T1", 0.03f, 0.07f, 0.47f, 0.48f)});
    return s;
}

int main() {
    const int RUNS = 300;
    std::printf("{\n  \"runs\": %d,\n  \"leave_no_items\": [\n", RUNS);
    const int leaveMins[] = {2, 3, 5, 8, 10};
    for (int li = 0; li < 5; li++) {
        Config c; c.leaveNoItemsMs = leaveMins[li] * 60000u;
        int wrong = 0; double blockedSum = 0;
        for (int r = 0; r < RUNS; r++) {
            Noise n(7000 + r);
            // 1) step out without belongings for 1-10 minutes, then come back
            SeatLogic s = make(c);
            double outFor = 60 + n.U(n.rng) * 540;
            bool released = false;
            for (double t = 0; t < 60 + outFor + 20; t += 0.1) {
                bool here = t < 60 || t >= 60 + outFor;
                for (auto &ch : s.update(n.frame(here), (uint32_t)(t * 1000))) released |= ch.to == ABANDONED;
            }
            wrong += released;
            // 2) really leave: minutes until released
            SeatLogic s2 = make(c);
            double relAt = -1;
            for (double t = 0; t < 60 + 15 * 60 && relAt < 0; t += 0.1) {
                for (auto &ch : s2.update(n.frame(t < 60), (uint32_t)(t * 1000)))
                    if (ch.to == ABANDONED) relAt = t;
            }
            blockedSum += (relAt - 60) / 60.0;
        }
        std::printf("    {\"leave_no_items_min\": %d, \"wrongly_released_pct\": %.1f, \"empty_table_blocked_min\": %.2f}%s\n",
                    leaveMins[li], 100.0 * wrong / RUNS, blockedSum / RUNS, li < 4 ? "," : "");
    }
    std::printf("  ],\n  \"occupy_confirm\": [\n");
    const int confirmS[] = {1, 2, 3, 5, 8};
    for (int ci = 0; ci < 5; ci++) {
        Config c; c.occupyConfirmMs = confirmS[ci] * 1000u;
        int falseOcc = 0; double sitSum = 0;
        for (int r = 0; r < RUNS; r++) {
            Noise n(9000 + r);
            SeatLogic s = make(c);
            double passFor = 1 + n.U(n.rng) * 3;  // walking past: 1-4 s inside the zone
            bool occ = false;
            for (double t = 0; t < 10 + passFor + 10; t += 0.1) {
                bool here = t >= 10 && t < 10 + passFor;
                for (auto &ch : s.update(n.frame(here, 0.1f + (float)(t - 10) / (float)passFor * 0.3f), (uint32_t)(t * 1000)))
                    occ |= ch.to == OCCUPIED;
            }
            falseOcc += occ;
            SeatLogic s2 = make(c);
            double at = -1;
            for (double t = 0; t < 40 && at < 0; t += 0.1)
                for (auto &ch : s2.update(n.frame(t >= 5), (uint32_t)(t * 1000)))
                    if (ch.to == OCCUPIED) at = t - 5;
            sitSum += at;
        }
        std::printf("    {\"occupy_confirm_s\": %d, \"walk_past_shown_occupied_pct\": %.1f, \"sit_to_occupied_s\": %.2f}%s\n",
                    confirmS[ci], 100.0 * falseOcc / RUNS, sitSum / RUNS, ci < 4 ? "," : "");
    }
    std::printf("  ]\n}\n");
    return 0;
}
