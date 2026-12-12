// Simulated scenario tests for seat_logic.h (step 8/11 pre-check, before the real test room).
// Feeds noisy, synthetic detections (missed frames, box jitter, false detections) through the
// real seat logic, 100 runs per scenario, and reports the step 11 metrics.
//
//   g++ -std=c++17 -O2 -I../seatsaver_cam sim_scenarios.cpp -o sim && ./sim > ../../tests/sim_results.json
#include <cmath>
#include <cstdio>
#include <cstring>
#include <random>
#include <string>
#include <vector>

#include "seat_logic.h"

using namespace seat;

struct Segment { double from, to; int people; bool bag; };  // seconds; ground truth for table T1
struct Scenario { const char *name; std::vector<Segment> truth; double missRate; double falsePersonRate; double endS; };

static Zone rect(const char *id, float x0, float y0, float x1, float y1) {
    Zone z; memset(z.id, 0, sizeof(z.id)); strncpy(z.id, id, sizeof(z.id) - 1);
    z.poly = {{x0, y0}, {x1, y0}, {x1, y1}, {x0, y1}}; return z;
}

struct Metrics {
    int runs = 0, wrongReleases = 0, falseOccupied = 0, missedRelease = 0;
    double leaveToAwaySum = 0, leaveToReleaseSum = 0; int leaveSamples = 0, releaseSamples = 0;
    double framesCorrect = 0, framesTotal = 0;
};

// What the state *should* be at time t, given the rules (used for frame accuracy).
static State expected(const Scenario &sc, double t) {
    const double confirm = 5, away = 30, noItems = 300, abandon = 600;
    State s = FREE; double since = 0; bool hadPerson = false;
    for (double x = 0; x <= t; x += 0.5) {
        int people = 0; bool bag = false;
        for (auto &g : sc.truth) if (x >= g.from && x < g.to) { people = g.people; bag = g.bag; }
        static double presentSince, emptySince, bagSince;
        if (x == 0) { presentSince = -1; emptySince = 0; bagSince = -1; }
        if (bag) { if (bagSince < 0) bagSince = x; } else bagSince = -1;
        if (people) { if (presentSince < 0) presentSince = x; emptySince = -1; }
        else { presentSince = -1; if (emptySince < 0) emptySince = x; }
        bool confirmed = presentSince >= 0 && x - presentSince >= confirm;
        switch (s) {
            case FREE: if (confirmed) { s = OCCUPIED; since = x; hadPerson = true; }
                       else if (bag && !people && bagSince >= 0 && x - bagSince >= away) { s = AWAY; since = x; } break;
            case OCCUPIED: if (!people && emptySince >= 0 && x - emptySince >= away) { s = AWAY; since = x; } break;
            case AWAY: if (confirmed) { s = OCCUPIED; since = x; }
                       else if (x - since >= abandon) { s = ABANDONED; since = x; }
                       else if (hadPerson && !bag && x - since >= noItems) { s = ABANDONED; since = x; }
                       else if (!hadPerson && !bag && x - since >= 10) { s = FREE; since = x; } break;
            case ABANDONED: if (confirmed) { s = OCCUPIED; since = x; hadPerson = true; }
                            else if (!bag && x - since >= 10) { s = FREE; since = x; hadPerson = false; } break;
        }
    }
    return s;
}

static Metrics run(const Scenario &sc, int runs) {
    Metrics m;
    for (int r = 0; r < runs; r++) {
        std::mt19937 rng(1000 + r);
        std::uniform_real_distribution<float> U(0, 1);
        std::normal_distribution<float> J(0, 0.006f);
        SeatLogic s;
        s.setZones({rect("T1", 0.03f, 0.07f, 0.47f, 0.48f), rect("T2", 0.53f, 0.07f, 0.97f, 0.48f)});
        double lastPersonT = -1, leaveT = -1; bool released = false, sawAway = false;
        bool burst = false;
        for (double t = 0; t < sc.endS; t += 0.1) {
            int people = 0; bool bag = false;
            for (auto &g : sc.truth) if (t >= g.from && t < g.to) { people = g.people; bag = g.bag; }
            if (people) lastPersonT = t;
            if (!people && lastPersonT >= 0 && leaveT < 0) leaveT = t;
            if (people) leaveT = -1;
            std::vector<Detection> d;
            // Missed detections come in bursts (someone leans out of view, occlusion).
            if (U(rng) < 0.02f) burst = !burst;
            for (int p = 0; p < people; p++) {
                if (U(rng) < sc.missRate || (burst && U(rng) < 0.7f)) continue;
                float cx = 0.12f + 0.1f * p + J(rng), cy = 0.25f + J(rng);
                d.push_back({PERSON, 60 + (int)(U(rng) * 35), {cx - 0.06f, cy - 0.2f, cx + 0.06f, cy + 0.1f}});
            }
            if (bag && U(rng) > 0.25f) d.push_back({BACKPACK, 55, {0.3f, 0.35f, 0.36f, 0.42f}});
            if (U(rng) < sc.falsePersonRate) d.push_back({PERSON, 50, {0.2f, 0.1f, 0.3f, 0.4f}});
            auto ch = s.update(d, (uint32_t)(t * 1000));
            for (auto &c : ch) {
                if (c.table != 0) continue;
                if (c.to == OCCUPIED && people == 0 && lastPersonT < 0) m.falseOccupied++;
                if (c.to == AWAY && leaveT >= 0 && !sawAway) { m.leaveToAwaySum += t - leaveT; m.leaveSamples++; sawAway = true; }
                if (c.to == ABANDONED) {
                    released = true;
                    if (people > 0) m.wrongReleases++;
                    // A release within the grace periods of someone's own return counts as wrong.
                    bool returnsSoon = false;
                    for (auto &g : sc.truth) if (g.people && g.from > t && g.from - t < 60) returnsSoon = true;
                    if (returnsSoon) m.wrongReleases++;
                    if (leaveT >= 0) { m.leaveToReleaseSum += t - leaveT; m.releaseSamples++; }
                }
            }
            if (fmod(t, 1.0) < 0.1) {
                m.framesTotal++;
                if (s.tables[0].state == expected(sc, t)) m.framesCorrect++;
            }
        }
        if (expected(sc, sc.endS - 0.5) == FREE || expected(sc, sc.endS - 0.5) == ABANDONED) {
            if (!released && s.tables[0].state != FREE && s.tables[0].state != ABANDONED) m.missedRelease++;
        }
        m.runs++;
    }
    return m;
}

int main() {
    const double M = 60;
    std::vector<Scenario> scenarios = {
        {"normal_stay_then_leave", {{10, 10 + 40 * M, 1, false}}, 0.15, 0.0005, 10 + 40 * M + 8 * M},
        {"restroom_break_within_grace", {{10, 10 + 20 * M, 1, true}, {10 + 20 * M, 10 + 24 * M, 0, true},
                                         {10 + 24 * M, 10 + 40 * M, 1, true}}, 0.15, 0.0005, 10 + 41 * M},
        {"bag_left_nobody_returns", {{10, 10 + 10 * M, 1, true}, {10 + 10 * M, 10 + 25 * M, 0, true}}, 0.15, 0.0005, 10 + 25 * M},
        {"seat_saved_with_bag_only", {{10, 10 + 12 * M, 0, true}}, 0.15, 0.0005, 10 + 13 * M},
        {"group_of_3", {{10, 10 + 30 * M, 3, true}, {10 + 30 * M, 10 + 38 * M, 0, false}}, 0.15, 0.0005, 10 + 38 * M},
        {"lights_dimmed_more_misses", {{10, 10 + 30 * M, 1, true}}, 0.45, 0.0005, 10 + 31 * M},
        {"noisy_false_detections", {{10, 10 + 20 * M, 1, false}}, 0.15, 0.01, 10 + 28 * M},
    };
    std::printf("{\n  \"runs_per_scenario\": 100,\n  \"scenarios\": [\n");
    for (size_t i = 0; i < scenarios.size(); i++) {
        Metrics m = run(scenarios[i], 100);
        std::printf("    {\"name\": \"%s\", \"miss_rate\": %.2f, \"state_accuracy\": %.3f, \"wrong_releases\": %d, "
                    "\"false_occupied\": %d, \"missed_releases\": %d, \"mean_s_leave_to_away\": %.1f, "
                    "\"mean_s_leave_to_release\": %.1f}%s\n",
                    scenarios[i].name, scenarios[i].missRate, m.framesCorrect / m.framesTotal, m.wrongReleases,
                    m.falseOccupied, m.missedRelease,
                    m.leaveSamples ? m.leaveToAwaySum / m.leaveSamples : -1.0,
                    m.releaseSamples ? m.leaveToReleaseSum / m.releaseSamples : -1.0,
                    i + 1 < scenarios.size() ? "," : "");
    }
    std::printf("  ]\n}\n");
    return 0;
}
