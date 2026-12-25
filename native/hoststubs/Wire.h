#pragma once
#include "Arduino.h"
#define I2C_BUFFER_LENGTH 128
// I2C master: every transfer is handed to the Python side as one transaction.
class TwoWire : public Stream {
  public:
    explicit TwoWire(uint8_t bus = 0) { (void)bus; }
    bool begin(int sda = -1, int scl = -1, uint32_t frequency = 0);
    bool end() { return true; }
    bool setClock(uint32_t frequency) { if (frequency) _clock = frequency; return true; }
    uint32_t getClock() { return _clock; }
    void setTimeOut(uint16_t) {}
    void beginTransmission(uint8_t address) { _txAddress = address; _txLength = 0; }
    void beginTransmission(int address) { beginTransmission((uint8_t)address); }
    uint8_t endTransmission(bool sendStop = true);
    size_t requestFrom(uint8_t address, size_t len, bool sendStop = true);
    size_t requestFrom(uint8_t address, uint8_t len) { return requestFrom(address, (size_t)len, true); }
    size_t requestFrom(int address, int len) { return requestFrom((uint8_t)address, (size_t)len, true); }
    size_t requestFrom(uint8_t address, uint8_t len, uint8_t stop) { return requestFrom(address, (size_t)len, stop != 0); }
    size_t write(uint8_t c) override;
    size_t write(const uint8_t *data, size_t len) override;
    using Print::write;
    int available() override { return (int)(_rxLength - _rxIndex); }
    int read() override { return _rxIndex < _rxLength ? _rx[_rxIndex++] : -1; }
    int peek() override { return _rxIndex < _rxLength ? _rx[_rxIndex] : -1; }
    void flush() override {}
  private:
    uint32_t _clock = 100000;
    uint8_t _txAddress = 0;
    uint8_t _tx[256];
    size_t _txLength = 0;
    uint8_t _rx[256];
    size_t _rxLength = 0, _rxIndex = 0;
};
extern TwoWire Wire;
extern TwoWire Wire1;
