// config.h — edit these before uploading. Keep real passwords out of git (see device/README.md).
#pragma once

// ---- Wi-Fi, PC address and device key
// These come from backend/.env (WIFI_SSID, WIFI_PASS, SERVER_HOST, DEVICE_API_KEY): scripts\device.ps1
// writes them into secrets.h (not in git) before every build, using this PC's IP if SERVER_HOST is empty.
#if __has_include("secrets.h")
#include "secrets.h"
#endif
#ifndef WIFI_SSID
#define WIFI_SSID       "YOUR_WIFI_NAME"      // 2.4 or 5 GHz
#endif
#ifndef WIFI_PASS
#define WIFI_PASS       "YOUR_WIFI_PASSWORD"
#endif
#ifndef WIFI_SSID2
#define WIFI_SSID2      ""                    // optional second network (e.g. a phone hotspot); "" = none
#endif
#ifndef WIFI_PASS2
#define WIFI_PASS2      ""
#endif
#ifndef WIFI_SSID3
#define WIFI_SSID3      ""                    // optional third network; "" = none
#endif
#ifndef WIFI_PASS3
#define WIFI_PASS3      ""
#endif
#ifndef SERVER_HOST
#define SERVER_HOST     "192.168.1.20"        // the PC running backend/, on the same network
#endif
#ifndef DEVICE_API_KEY
#define DEVICE_API_KEY  "dev-device-key-change-me"   // must match DEVICE_API_KEY in backend/.env
#endif
#define SERVER_PORT     8000
#define DEVICE_ID       "cam-01"

// ---- Features
#define ENABLE_RTSP     1   // live video (rtsp://<board-ip>:554) for zone calibration and the staff view
#define LOG_DETECTIONS  1   // 1 = per-frame CSV lines for each person track and bag (room tests; see detlog.h)
#define ENABLE_SD       1   // keep events on the microSD card while Wi-Fi is down (step 12)

// ---- Detection
#define NN_WIDTH        576
#define NN_HEIGHT       320
#define NN_FPS          10
#define CONF_THRESHOLD  0.45f
#define NMS_THRESHOLD   0.30f

// ---- Seat timers (milliseconds). Tune in step 11.
#define OCCUPY_CONFIRM_MS   5000UL     // person present this long -> occupied (3 s let 59% of walk-pasts through)
#define AWAY_AFTER_MS       30000UL    // nobody this long -> away
#define LEAVE_NO_ITEMS_MS   300000UL   // away with no belongings this long -> released (5 min; checked-in
                                       // customers still get 10 min: the backend holds their session)
#define ABANDON_AFTER_MS    600000UL   // away this long -> released (10 min)
#define CLEAR_AFTER_MS      10000UL    // released and empty this long -> free

// ---- Time
#define NTP_SERVER      "pool.ntp.org"
