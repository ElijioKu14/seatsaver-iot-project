// Checks detlog.h prints the CSV lines serial_monitor.py expects:  g++ -std=c++17 -I../seatsaver_cam test_detlog.cpp && ./a.out
#include <cstdio>
#include <cstring>
#include <string>

#include "detlog.h"

using namespace seat;

// Stand-in for Arduino's Serial with the print overloads detlog.h uses.
struct FakeSerial {
    std::string text;
    void print(const char *s) { text += s; }
    void print(unsigned long v) { text += std::to_string(v); }
    void print(float v, int digits) { char b[32]; std::snprintf(b, sizeof b, "%.*f", digits, v); text += b; }
    template <class T> void println(T v) { print(v); text += "\r\n"; }
    void println(float v, int digits) { print(v, digits); text += "\r\n"; }
};

static int failures = 0;
#define CHECK(c, m) do { if (!(c)) { failures++; std::printf("  FAIL: %s\n", m); } } while (0)

int main() {
    SeatLogic s;
    Zone z; std::strncpy(z.id, "T1", sizeof(z.id)); z.poly = {{0.f, 0.f}, {0.5f, 0.f}, {0.5f, 1.f}, {0.f, 1.f}};
    s.setZones({z});
    std::vector<Detection> dets = {{PERSON, 80, {0.20f, 0.20f, 0.30f, 0.60f}}, {BACKPACK, 66, {0.10f, 0.70f, 0.14f, 0.74f}},
                                   {LAPTOP, 51, {0.70f, 0.70f, 0.80f, 0.74f}}};
    s.update(dets, 1000);
    s.update(dets, 1100);
    FakeSerial out;
    logDetections(out, s, dets, 1100);
    std::printf("%s", out.text.c_str());
    CHECK(out.text.find("LOG,1100,") == 0, "person line first, with the frame time");
    CHECK(out.text.find(",T1,0.250,0.500,2\r\n") != std::string::npos, "person in T1 at its anchor point, 2 hits");
    CHECK(out.text.find("OBJ,1100,backpack,66,T1,0.120,0.730\r\n") != std::string::npos, "backpack in T1");
    CHECK(out.text.find("OBJ,1100,laptop,51,-,") != std::string::npos, "laptop outside every zone");
    FakeSerial none;
    logDetections(none, s, dets, 5000);   // tracks not seen at this time: no LOG lines
    CHECK(none.text.find("LOG,") == std::string::npos, "stale tracks are not logged");
    std::printf("%s\n", failures ? "FAILED" : "detlog: all checks passed");
    return failures ? 1 : 0;
}
