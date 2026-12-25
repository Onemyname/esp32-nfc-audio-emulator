#pragma once
#include "NetworkClient.h"
class NetworkClientSecure : public NetworkClient {
  public:
    void setInsecure() {}
    void setCACert(const char *) {}
    void setHandshakeTimeout(unsigned long) {}
};
