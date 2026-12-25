#pragma once
#include "Arduino.h"
// SPI is only compiled, never used on the bus: the SD card is a host folder.
#define SPI_LSBFIRST 0
#define SPI_MSBFIRST 1
#define SPI_MODE0 0
#define SPI_MODE1 1
#define SPI_MODE2 2
#define SPI_MODE3 3
#define SPI_HAS_TRANSACTION 1
#define FSPI 0
#define HSPI 1
typedef uint8_t BitOrder;
class SPISettings {
  public:
    SPISettings(uint32_t clock = 1000000, uint8_t bitOrder = MSBFIRST, uint8_t dataMode = SPI_MODE0) : _clock(clock), _bitOrder(bitOrder), _dataMode(dataMode) {}
    uint32_t _clock; uint8_t _bitOrder; uint8_t _dataMode;
};
class SPIClass {
  public:
    explicit SPIClass(uint8_t bus = FSPI) { (void)bus; }
    bool begin(int8_t sck = -1, int8_t miso = -1, int8_t mosi = -1, int8_t ss = -1) { (void)sck; (void)miso; (void)mosi; (void)ss; return true; }
    void end() {}
    void beginTransaction(SPISettings) {}
    void endTransaction() {}
    uint8_t transfer(uint8_t) { return 0xFF; }
    void transfer(void *data, uint32_t size) { memset(data, 0xFF, size); }
    void transferBytes(const uint8_t *, uint8_t *out, uint32_t size) { if (out) memset(out, 0xFF, size); }
    void setFrequency(uint32_t) {}
    void setBitOrder(uint8_t) {}
    void setDataMode(uint8_t) {}
};
extern SPIClass SPI;
