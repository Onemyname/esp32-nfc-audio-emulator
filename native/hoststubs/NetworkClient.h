#pragma once
#include "Arduino.h"
#include "IPAddress.h"
#include "Client.h"
// There is no network on the host: every connection attempt fails.
class NetworkClient : public Client {
  public:
    int connect(IPAddress, uint16_t) override { return 0; }
    int connect(const char *, uint16_t) override { return 0; }
    int connect(const char *, uint16_t, int32_t) { return 0; }
    int connect(IPAddress, uint16_t, int32_t) { return 0; }
    size_t write(uint8_t) override { return 0; }
    size_t write(const uint8_t *, size_t) override { return 0; }
    using Print::write;
    int available() override { return 0; }
    int read() override { return -1; }
    int read(uint8_t *, size_t) override { return -1; }
    size_t readBytes(uint8_t *, size_t) override { return 0; }
    size_t readBytes(char *, size_t) override { return 0; }
    int peek() override { return -1; }
    void flush() override {}
    void stop() override {}
    uint8_t connected() override { return 0; }
    operator bool() override { return false; }
    void setTimeout(uint32_t) {}
    void setConnectionTimeout(uint32_t) {}
    int setNoDelay(bool) { return 0; }
    int fd() const { return -1; }
};
