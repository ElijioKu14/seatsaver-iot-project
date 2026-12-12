/*
  SeatSaver camera firmware for the Realtek AMB82-mini (AmebaPro2 Arduino core 4.1.0).

  - YOLOv4-tiny person/bag/laptop detection on the NPU (Realtek NNObjectDetection)
  - anonymous person IDs, table zones and seat timers (seat_logic.h)
  - posts each seat-state change to the SeatSaver backend over Wi-Fi (in its own task: a slow or missing
    server never pauses the seat logic)
  - keeps events on the microSD card while Wi-Fi is down and replays them in order (no duplicates)
  - clock from NTP (or the backend's /api/time), kept by the on-chip RTC

  Privacy: frames never leave the board except the optional live RTSP view used for zone calibration
  (ENABLE_RTSP in config.h). Nothing is recorded. Only table IDs, states and counts are sent.

  Edit config.h, then build/upload with arduino-cli (see device/README.md).
*/

#include "config.h"   // first: the feature switches below depend on it
#include <WiFi.h>
#include <WiFiUdp.h>
#include <NTPClient.h>
#include <time.h>
#include "StreamIO.h"
#include "VideoStream.h"
#include "NNObjectDetection.h"
#include "rtc.h"
#if ENABLE_RTSP
#include "RTSP.h"
#include "VideoStreamOverlay.h"
#endif
#if ENABLE_SD
#include "AmebaFatFS.h"
#endif

#include "FreeRTOS.h"
#include "task.h"
#include "semphr.h"

#include "seat_logic.h"
#include "detlog.h"
#include "zones.h"

#define CHANNEL_RTSP 0
#define CHANNEL_NN   3
#define FW_VERSION   "seatsaver-cam 0.5.1"

VideoSetting configRtsp(VIDEO_FHD, 30, VIDEO_H264, 0);
VideoSetting configNN(NN_WIDTH, NN_HEIGHT, NN_FPS, VIDEO_RGB, 0);
NNObjectDetection ObjDet;
StreamIO nnStreamer(1, 1);
#if ENABLE_RTSP
RTSP rtsp;
StreamIO rtspStreamer(1, 1);
#endif
#if ENABLE_SD
AmebaFatFS fs;
bool sdReady = false;
char backlogPath[128];
#endif

WiFiUDP ntpUDP;

// ---- Finding the server (PC or laptop) on whatever network the board joins
// The server broadcasts "SEATSAVER port=8000" on UDP FIND_PORT every 2 s and answers "SEATSAVER?" questions.
// The compiled-in SERVER_HOST is only the starting guess, so a laptop works without re-uploading.
const uint16_t FIND_PORT = 37020;
WiFiUDP findUDP;
bool findStarted = false;
uint32_t lastFindMs = 0;
char serverHost[32] = SERVER_HOST;
uint16_t serverPort = SERVER_PORT;
NTPClient ntp(ntpUDP, NTP_SERVER, 0, 3600000UL);

seat::SeatLogic logic;
std::vector<String> backlog;          // events not yet accepted by the backend (oldest first)
const size_t BACKLOG_MAX = 500;
volatile uint32_t nnFrames = 0;       // frames processed by the NPU (for FPS)
uint32_t bootId = 0, eventCounter = 0;
bool clockSet = false;
bool heartbeatSent = false;
uint32_t lastStatusMs = 0, lastHeartbeatMs = 0, lastWifiTryMs = 0, lastNtpMs = 0;
uint32_t netRetryAt = 0, netBackoffMs = 0;   // after a failed connect, wait before trying the server again

// All Wi-Fi/server work runs in its own task (netTask), so a slow or unreachable server never stalls
// the seat logic. This lock guards what both tasks touch: the backlog, the SD file, a new table layout.
SemaphoreHandle_t netLock;
struct Lock {
    Lock() { xSemaphoreTake(netLock, portMAX_DELAY); }
    ~Lock() { xSemaphoreGive(netLock); }
};
std::vector<seat::Zone> pendingZones;
volatile bool pendingZonesReady = false;
uint32_t framesAtLastStatus = 0;
float fps = 0;

// ------------------------------------------------------------------ helpers

void nnCallback(std::vector<ObjectDetectionResult> results) {
    (void)results;
    nnFrames++;
}

bool wifiUp() { return WiFi.status() == WL_CONNECTED; }

// Wi-Fi networks to try, in turn: WIFI_SSID, then WIFI_SSID2 and WIFI_SSID3 if set (e.g. phone hotspots).
const char *wifiSsids[] = { WIFI_SSID, WIFI_SSID2, WIFI_SSID3 };
const char *wifiPasses[] = { WIFI_PASS, WIFI_PASS2, WIFI_PASS3 };
int wifiNext = 0;

void wifiBeginNext() {
    // skip networks that aren't set
    for (int k = 0; k < 3 && wifiSsids[wifiNext][0] == 0; k++) wifiNext = (wifiNext + 1) % 3;
    const char *ssid = wifiSsids[wifiNext], *pass = wifiPasses[wifiNext];
    wifiNext = (wifiNext + 1) % 3;
    Serial.print("[wifi] connecting to ");
    Serial.println(ssid);
    WiFi.begin((char *)ssid, (char *)pass);
}

// When the Wi-Fi can't be joined, list what the board can see: a typo in the name, or a network the
// board can't hear (5 GHz channel, too far away), shows up here.
void printWifiScan() {
    int n = WiFi.scanNetworks();
    Serial.print("[wifi] could not join any configured network. Networks the board can see: ");
    Serial.println(n);
    for (int i = 0; i < n && i < 20; i++) {
        Serial.print("[wifi]   \"");
        Serial.print(WiFi.SSID(i));
        Serial.print("\"  signal ");
        Serial.print((int)WiFi.RSSI(i));
        Serial.println(" dBm");
    }
}

void connectWifi(uint32_t waitMs) {
    uint32_t start = millis();
    while (!wifiUp() && millis() - start < waitMs) {
        wifiBeginNext();
        delay(2000);
    }
    if (wifiUp()) {
        Serial.print("[wifi] connected, IP ");
        Serial.println(WiFi.localIP());
    } else {
        printWifiScan();
    }
}

void isoNow(char *out, size_t n) {
    if (!clockSet) { out[0] = 0; return; }
    time_t t = (time_t)rtc.Read();
    struct tm *g = gmtime(&t);
    strftime(out, n, "%Y-%m-%dT%H:%M:%SZ", g);
}

// Minimal HTTP/1.1 request. Returns the status code, or -1 if the server can't be reached.
int httpRequest(const char *method, const char *path, const char *body, String *response) {
    if (!wifiUp()) return -1;
    WiFiClient client;
    if (!client.connect(serverHost, serverPort)) return -1;
    size_t len = body ? strlen(body) : 0;
    client.print(method); client.print(" "); client.print(path); client.println(" HTTP/1.1");
    client.print("Host: "); client.print(serverHost); client.print(":"); client.println(serverPort);
    client.print("X-Device-Key: "); client.println(DEVICE_API_KEY);
    client.println("Content-Type: application/json");
    client.print("Content-Length: "); client.println((int)len);
    client.println("Connection: close");
    client.println();
    if (len) client.print(body);
    uint32_t start = millis();
    String head;
    while (client.connected() && millis() - start < 4000) {
        while (client.available()) {
            char c = client.read();
            if (response) *response += c;
            else if (head.length() < 16) head += c;
        }
        if (!response && head.length() >= 12) break;
        delay(5);
    }
    while (response && client.available()) *response += (char)client.read();
    client.stop();
    const String &r = response ? *response : head;
    if (!r.startsWith("HTTP/1.")) return -1;
    return r.substring(9, 12).toInt();
}

void syncClock() {
    long long epoch = 0;
    ntp.begin();
    if (ntp.forceUpdate()) epoch = ntp.getEpochTime();
    if (epoch < 1700000000LL) {  // NTP blocked? ask the backend instead
        String resp;
        if (httpRequest("GET", "/api/time", nullptr, &resp) == 200) {
            int i = resp.indexOf("\"epoch\":");
            if (i > 0) epoch = resp.substring(i + 8).toInt();
        }
    }
    if (epoch > 1700000000LL) {
        rtc.Write(epoch);
        clockSet = true;
        char iso[32];
        isoNow(iso, sizeof(iso));
        Serial.print("[time] clock set: ");
        Serial.println(iso);
    } else {
        Serial.println("[time] could not set the clock (events will use the server's receive time)");
    }
    lastNtpMs = millis();
}

// ------------------------------------------------------------------ offline backlog (microSD)

void sdAppend(const String &line) {
#if ENABLE_SD
    if (!sdReady) return;
    File f = fs.open(backlogPath);
    if (!f) return;
    f.seek(f.size());
    f.println(line);
    f.close();
#endif
}

void sdRewrite() {
#if ENABLE_SD
    if (!sdReady) return;
    fs.remove(backlogPath);
    if (backlog.empty()) return;
    File f = fs.open(backlogPath);
    if (!f) return;
    for (size_t i = 0; i < backlog.size(); i++) f.println(backlog[i]);
    f.close();
#endif
}

void sdLoad() {
#if ENABLE_SD
    // No card (or unreadable card): keep events in memory only. Touching the file system after a failed
    // begin() crashed the board on the first offline seat change (2026-10-17, Usage Fault in the tick ISR).
    if (!fs.begin() || fs.getRootPath() == NULL) {
        sdReady = false;
        Serial.println("[sd] no microSD card: offline events are kept in memory only");
        return;
    }
    snprintf(backlogPath, sizeof(backlogPath), "%s%s", fs.getRootPath(), "seatsaver_backlog.jsonl");
    sdReady = true;
    if (!fs.exists(backlogPath)) { Serial.println("[sd] ready, no backlog"); return; }
    File f = fs.open(backlogPath);
    String line;
    while (f && f.available()) {
        char c = f.read();
        if (c == '\n') { line.trim(); if (line.length() > 2 && backlog.size() < BACKLOG_MAX) backlog.push_back(line); line = ""; }
        else line += c;
    }
    if (f) f.close();
    Serial.print("[sd] loaded backlog events: ");
    Serial.println((int)backlog.size());
#endif
}

void queueEvent(const String &json) {   // seat loop: the network task sends it within ~0.2 s
    Lock l;
    if (backlog.size() >= BACKLOG_MAX) backlog.erase(backlog.begin());
    backlog.push_back(json);
    sdAppend(json);
}

// Network task: send queued events oldest-first in batches; drop them only when the backend accepts them.
bool flushBacklog() {
    while (wifiUp()) {
        String body;
        size_t n;
        {
            Lock l;
            if (backlog.empty()) return true;
            n = backlog.size() < 20 ? backlog.size() : 20;
            body = "{\"events\":[";
            for (size_t i = 0; i < n; i++) { if (i) body += ","; body += backlog[i]; }
            body += "]}";
        }
        int code = httpRequest("POST", "/api/device/batch", body.c_str(), nullptr);
        if (code != 200) {
            Serial.print("[net] sending events failed, code ");
            Serial.println(code);
            return false;
        }
        {
            Lock l;
            backlog.erase(backlog.begin(), backlog.begin() + n);
            sdRewrite();
        }
        Serial.print("[net] sent events: ");
        Serial.println((int)n);
    }
    return false;
}

// ------------------------------------------------------------------ seat events

void publishChange(const seat::Change &c) {
    char ts[32];
    isoNow(ts, sizeof(ts));
    char json[256];
    snprintf(json, sizeof(json),
             "{\"table_id\":\"%s\",\"state\":\"%s\",\"people\":%u,\"objects\":%u,\"device_id\":\"%s\","
             "\"event_uid\":\"%s-%08lx-%lu\"%s%s%s}",
             logic.zones[c.table].id, seat::stateName(c.to), (unsigned)c.people, c.objects ? 1u : 0u, DEVICE_ID,
             DEVICE_ID, (unsigned long)bootId, (unsigned long)(++eventCounter),
             ts[0] ? ",\"device_ts\":\"" : "", ts, ts[0] ? "\"" : "");
    Serial.print("[seat] ");
    Serial.print(logic.zones[c.table].id);
    Serial.print(" ");
    Serial.print(seat::stateName(c.from));
    Serial.print(" -> ");
    Serial.println(seat::stateName(c.to));
    queueEvent(String(json));  // the network task sends it (or keeps it until the server is back)
}

void applyConfig() {
    logic.cfg.minPersonScore = (int)(CONF_THRESHOLD * 100);
    logic.cfg.occupyConfirmMs = OCCUPY_CONFIRM_MS;
    logic.cfg.awayAfterMs = AWAY_AFTER_MS;
    logic.cfg.leaveNoItemsMs = LEAVE_NO_ITEMS_MS;
    logic.cfg.abandonAfterMs = ABANDON_AFTER_MS;
    logic.cfg.clearAfterMs = CLEAR_AFTER_MS;
}

#if ENABLE_RTSP
void drawOverlay() {
    int w = configRtsp.width(), h = configRtsp.height();
    // Keep every coordinate inside the frame: the OSD library doesn't check bounds.
    auto X = [w](float v) { int x = (int)(v * w); return x < 0 ? 0 : (x > w - 1 ? w - 1 : x); };
    auto Y = [h](float v) { int y = (int)(v * h); return y < 0 ? 0 : (y > h - 1 ? h - 1 : y); };
    OSD.createBitmap(CHANNEL_RTSP);
    for (size_t z = 0; z < logic.zones.size(); z++) {
        const std::vector<seat::Point> &p = logic.zones[z].poly;
        uint32_t color = logic.tables[z].state == seat::FREE ? OSD_COLOR_GREEN
                       : logic.tables[z].state == seat::OCCUPIED ? OSD_COLOR_RED : OSD_COLOR_YELLOW;
        for (size_t i = 0; i < p.size(); i++) {
            const seat::Point &a = p[i], &b = p[(i + 1) % p.size()];
            OSD.drawLine(CHANNEL_RTSP, X(a.x), Y(a.y), X(b.x), Y(b.y), 3, color);
        }
        char label[32];
        snprintf(label, sizeof(label), "%s %s", logic.zones[z].id, seat::stateName(logic.tables[z].state));
        OSD.drawText(CHANNEL_RTSP, X(p[0].x) + 6 < w - 200 ? X(p[0].x) + 6 : w - 200, Y(p[0].y) + 6 < h - 60 ? Y(p[0].y) + 6 : h - 60, label, color);
    }
    for (size_t i = 0; i < logic.tracks.size(); i++) {
        const seat::Track &t = logic.tracks[i];
        if (!t.confirmed()) continue;
        int x0 = X(t.box.x0), y0 = Y(t.box.y0), x1 = X(t.box.x1), y1 = Y(t.box.y1);
        if (x1 - x0 < 8 || y1 - y0 < 8) continue;
        OSD.drawRect(CHANNEL_RTSP, x0, y0, x1, y1, 3, OSD_COLOR_WHITE);
        char id[16];
        snprintf(id, sizeof(id), "ID %lu", (unsigned long)t.id);
        int th = OSD.getTextHeight(CHANNEL_RTSP);
        OSD.drawText(CHANNEL_RTSP, x0 < w - 200 ? x0 : w - 200, y0 >= th ? y0 - th : y0 + 4, id, OSD_COLOR_CYAN);
    }
    OSD.update(CHANNEL_RTSP);
}
#endif

// ---- Table layout from the server (Room setup in the staff view). No re-upload needed.
int zonesVersion = ZONES_VERSION;

void syncZones(int wanted) {
    String resp;
    int code = httpRequest("GET", "/api/device/zones.txt", nullptr, &resp);
    int split = resp.indexOf("\r\n\r\n");
    if (code != 200 || split < 0) {
        Serial.print("[seat] couldn't download the table layout, code ");
        Serial.println(code);
        return;
    }
    int v = -1;
    std::vector<seat::Zone> z;
    if (!seat::parseZonesText(resp.c_str() + split + 4, v, z)) {
        Serial.println("[seat] table layout from the server was unreadable; keeping the old one");
        return;
    }
    {
        Lock l;   // the seat loop switches to it on its next frame
        pendingZones = z;
        pendingZonesReady = true;
    }
    zonesVersion = v;
    Serial.print("[seat] new table layout v");
    Serial.print(v);
    Serial.print(": ");
    Serial.print((int)z.size());
    Serial.println(" tables");
    (void)wanted;
}

// Listen for the server's broadcast, and ask for it while no server has answered a heartbeat yet.
void findServer(uint32_t now) {
    if (!wifiUp()) { return; }
    if (!findStarted) {
        findStarted = findUDP.begin(FIND_PORT);
        if (!findStarted) return;
    }
    if (!heartbeatSent && now - lastFindMs > 3000) {
        lastFindMs = now;
        findUDP.beginPacket(IPAddress(255, 255, 255, 255), FIND_PORT);
        findUDP.write((const uint8_t *)"SEATSAVER?", 10);
        findUDP.endPacket();
    }
    for (int k = 0; k < 4 && findUDP.parsePacket() > 0; k++) {
        char buf[64];
        int len = findUDP.read((unsigned char *)buf, sizeof(buf) - 1);
        if (len <= 0) break;
        buf[len] = 0;
        if (strncmp(buf, "SEATSAVER port=", 15) != 0) continue;   // also skips our own question
        IPAddress ip = findUDP.remoteIP();
        if (ip[0] == 0) continue;   // no sender address
        char host[20];
        snprintf(host, sizeof(host), "%u.%u.%u.%u", ip[0], ip[1], ip[2], ip[3]);
        int port = atoi(buf + 15);
        if (port <= 0 || port > 65535) port = SERVER_PORT;
        // Switch only while the current server isn't confirmed, so two servers don't fight over the board.
        if (!heartbeatSent && (strcmp(host, serverHost) != 0 || port != serverPort)) {
            strncpy(serverHost, host, sizeof(serverHost) - 1);
            serverPort = (uint16_t)port;
            Serial.print("[net] found the SeatSaver server at ");
            Serial.print(serverHost); Serial.print(":"); Serial.println(serverPort);
            lastHeartbeatMs = now - 60000;   // say hello right away
            netRetryAt = now;
            netBackoffMs = 0;
        }
    }
}

// ------------------------------------------------------------------ network task

void backOff(uint32_t now) {
    netBackoffMs = netBackoffMs ? (netBackoffMs * 2 > 30000 ? 30000 : netBackoffMs * 2) : 5000;
    netRetryAt = now + netBackoffMs;
}

void heartbeat(uint32_t now) {
    lastHeartbeatMs = now;
    IPAddress ip = WiFi.localIP();
    char hb[200];
    snprintf(hb, sizeof(hb), "{\"device_id\":\"%s\",\"firmware\":\"%s\",\"fps\":%.1f,\"ip\":\"%u.%u.%u.%u\"}",
             DEVICE_ID, FW_VERSION, fps, ip[0], ip[1], ip[2], ip[3]);
    String reply;
    int code = httpRequest("POST", "/api/device/heartbeat", hb, &reply);
    if (!heartbeatSent || code != 200) {
        Serial.print("[net] heartbeat to "); Serial.print(serverHost); Serial.print(": ");
        Serial.println(code == 200 ? "ok" : (code == 401 ? "wrong device key" : "server not reachable"));
    }
    heartbeatSent = (code == 200);
    if (!heartbeatSent) { backOff(millis()); return; }
    netBackoffMs = 0;
    int k = reply.indexOf("\"zones_version\":");
    if (k >= 0) {
        int v = reply.substring(k + 16).toInt();
        if (v != zonesVersion) syncZones(v);
    }
}

// Wi-Fi reconnects, finding the server, heartbeats (board IP + new table layouts), sending events, clock.
void netTask(void *) {
    bool wasUp = wifiUp();
    for (;;) {
        uint32_t now = millis();
        bool up = wifiUp();
        if (up != wasUp) {
            wasUp = up;
            if (up) { Serial.print("[wifi] connected, IP "); Serial.println(WiFi.localIP()); }
            else { Serial.println("[wifi] disconnected"); heartbeatSent = false; findUDP.stop(); findStarted = false; }
        }
        if (!up) {
            if (now - lastWifiTryMs > 15000) { lastWifiTryMs = now; wifiBeginNext(); }
            vTaskDelay(200 / portTICK_PERIOD_MS);
            continue;
        }
        findServer(now);
        bool due = (int32_t)(now - netRetryAt) >= 0;
        if (due && ((!heartbeatSent && now - lastHeartbeatMs > 3000) || now - lastHeartbeatMs > 60000)) heartbeat(now);
        if (heartbeatSent && (int32_t)(millis() - netRetryAt) >= 0 && !flushBacklog()) {
            heartbeatSent = false;   // server gone: look for it again
            backOff(millis());
        }
        if (!clockSet || now - lastNtpMs > 3600000UL) {
            if (now - lastNtpMs > 60000) syncClock();
        }
        vTaskDelay(200 / portTICK_PERIOD_MS);
    }
}

// ------------------------------------------------------------------ setup / loop

void setup() {
    Serial.begin(115200);
    delay(500);
    Serial.println();
    Serial.println(FW_VERSION);

    netLock = xSemaphoreCreateMutex();
    rtc.Init();
    connectWifi(30000);
    if (wifiUp()) syncClock();
    bootId = (uint32_t)(rtc.Read() ^ (millis() << 8) ^ 0x5eA7);

    sdLoad();
    logic.setZones(buildZones());
    applyConfig();
    Serial.print("[seat] zones: ");
    Serial.println((int)logic.zones.size());

#if ENABLE_RTSP
    configRtsp.setBitrate(2 * 1024 * 1024);
    Camera.configVideoChannel(CHANNEL_RTSP, configRtsp);
#endif
    Camera.configVideoChannel(CHANNEL_NN, configNN);
    Camera.videoInit();

#if ENABLE_RTSP
    rtsp.configVideo(configRtsp);
    rtsp.begin();
    rtspStreamer.registerInput(Camera.getStream(CHANNEL_RTSP));
    rtspStreamer.registerOutput(rtsp);
    if (rtspStreamer.begin() != 0) Serial.println("[rtsp] StreamIO link start failed");
    Camera.channelBegin(CHANNEL_RTSP);
    OSD.configVideo(CHANNEL_RTSP, configRtsp);
    OSD.begin();
    Serial.print("[rtsp] live view: rtsp://");
    Serial.print(WiFi.localIP());
    Serial.print(":");
    Serial.println(rtsp.getPort());
#endif

    ObjDet.configVideo(configNN);
    ObjDet.configThreshold(CONF_THRESHOLD, NMS_THRESHOLD);
    ObjDet.setResultCallback(nnCallback);
    ObjDet.modelSelect(OBJECT_DETECTION, DEFAULT_YOLOV4TINY, NA_MODEL, NA_MODEL);
    ObjDet.begin();

    nnStreamer.registerInput(Camera.getStream(CHANNEL_NN));
    nnStreamer.setStackSize();
    nnStreamer.setTaskPriority();
    nnStreamer.registerOutput(ObjDet);
    if (nnStreamer.begin() != 0) Serial.println("[nn] StreamIO link start failed");
    Camera.channelBegin(CHANNEL_NN);
    Serial.println("[nn] YOLOv4-tiny running");

    if (xTaskCreate(netTask, "seatsaver_net", 4 * 1024, NULL, 1, NULL) != pdPASS)
        Serial.println("[net] couldn't start the network task");
}

void loop() {
    uint32_t now = millis();

    // 1) Detections -> tracker -> seat states
    std::vector<ObjectDetectionResult> results = ObjDet.getResult();
    std::vector<seat::Detection> dets;
    dets.reserve(results.size());
    for (size_t i = 0; i < results.size(); i++) {
        ObjectDetectionResult &r = results[i];
        int cls = r.type();
        if (cls != seat::PERSON && !seat::isBelonging(cls)) continue;
        seat::Detection d;
        d.cls = cls;
        d.score = r.score();
        d.box.x0 = r.xMin(); d.box.x1 = r.xMax(); d.box.y0 = r.yMin(); d.box.y1 = r.yMax();
        dets.push_back(d);
    }
    std::vector<seat::Change> changes = logic.update(dets, now);
    for (size_t i = 0; i < changes.size(); i++) publishChange(changes[i]);

#if LOG_DETECTIONS
    {   // once per camera frame (the loop runs twice as often as the NPU), see detlog.h
        static uint32_t loggedFrame = 0;
        uint32_t frame = nnFrames;
        if (frame != loggedFrame) { loggedFrame = frame; seat::logDetections(Serial, logic, dets, now); }
    }
#endif
#if ENABLE_RTSP
    drawOverlay();
#endif

    // 2) Once a second: status line with FPS and every table
    if (now - lastStatusMs >= 1000) {
        uint32_t frames = nnFrames;
        fps = (frames - framesAtLastStatus) * 1000.0f / (float)(now - lastStatusMs);
        framesAtLastStatus = frames;
        lastStatusMs = now;
        Serial.print("[status] fps="); Serial.print(fps, 1);
        Serial.print(" ids="); Serial.print((int)logic.confirmedTracks());
        size_t queued;
        { Lock l; queued = backlog.size(); }
        Serial.print(" backlog="); Serial.print((int)queued);
        Serial.print(heartbeatSent ? " server=ok" : " server=no");
        for (size_t z = 0; z < logic.zones.size(); z++) {
            Serial.print(" | "); Serial.print(logic.zones[z].id); Serial.print("=");
            Serial.print(seat::stateName(logic.tables[z].state));
            Serial.print(" p="); Serial.print(logic.tables[z].people);
            Serial.print(logic.tables[z].objects ? " items" : "");
        }
        Serial.println();
    }

    // 3) A new table layout from the network task? Switch to it between frames.
    if (pendingZonesReady) {
        Lock l;
        logic.setZones(pendingZones);
        pendingZonesReady = false;
    }

    delay(100);  // ~10 Hz, matches the NN frame rate
}
