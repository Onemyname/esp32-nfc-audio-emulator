#pragma once
#include "NetworkClient.h"
#define WL_CONNECTED 3
#define WL_DISCONNECTED 6
class WiFiClass {
  public:
    int status() { return WL_DISCONNECTED; }
    bool isConnected() { return false; }
    IPAddress localIP() { return IPAddress(); }
    int8_t RSSI() { return 0; }
};
extern WiFiClass WiFi;
