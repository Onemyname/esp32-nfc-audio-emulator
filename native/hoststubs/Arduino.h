// Arduino core for the host: enough for a sketch and its libraries to compile
// and run against the emulators.  String, Print, Stream and FS are the real
// files of the Arduino-ESP32 core; the build script copies them next to these stubs.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <math.h>
#include <stdarg.h>
#include <assert.h>
#include <ctype.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>
#include <ostream>
#include <stdexcept>
#include <string>
#include <vector>
typedef bool boolean;
typedef uint8_t byte;
typedef unsigned int word;
#include "esp_compat.h"
#include "esp32-hal-log.h"
#include "freertos/FreeRTOS.h"
#include "pgmspace.h"
#include "stdlib_noniso.h"
#include "binary.h"
#include "WCharacter.h"
#include "WString.h"
#include "Stream.h"
#include "esp_arduino_version.h"

#define LOW 0x0
#define HIGH 0x1
#define INPUT 0x01
#define OUTPUT 0x03
#define PULLUP 0x04
#define INPUT_PULLUP 0x05
#define PULLDOWN 0x08
#define INPUT_PULLDOWN 0x09
#define OPEN_DRAIN 0x10
#define LSBFIRST 0
#define MSBFIRST 1
#define PI 3.1415926535897932384626433832795
static const uint8_t SS = 10, MOSI = 11, MISO = 13, SCK = 12, SDA = 8, SCL = 9;
#define _min(a, b) ((a) < (b) ? (a) : (b))
#define _max(a, b) ((a) > (b) ? (a) : (b))

using std::abs;
using std::isinf;
using std::isnan;
using std::max;
using std::min;
using std::round;
#define constrain(amt, low, high) ((amt) < (low) ? (low) : ((amt) > (high) ? (high) : (amt)))
#define bitRead(value, bit) (((value) >> (bit)) & 0x01)
#define bitSet(value, bit) ((value) |= (1UL << (bit)))
#define bitClear(value, bit) ((value) &= ~(1UL << (bit)))
#define lowByte(w) ((uint8_t)((w) & 0xff))
#define highByte(w) ((uint8_t)((w) >> 8))
#define digitalPinToBitMask(pin) (1UL << ((pin) % 32))
#define portOutputRegister(port) ((volatile uint32_t *)nullptr)
#define digitalPinToPort(pin) (0)
#define portInputRegister(port) ((volatile uint32_t *)nullptr)

unsigned long millis();
unsigned long micros();
void delay(uint32_t ms);
void delayMicroseconds(uint32_t us);
void yield();
void pinMode(uint8_t pin, uint8_t mode);
void digitalWrite(uint8_t pin, uint8_t level);
int digitalRead(uint8_t pin);
uint16_t analogRead(uint8_t pin);
uint32_t analogReadMilliVolts(uint8_t pin);
long random(long howbig);
long random(long howsmall, long howbig);
long map(long x, long in_min, long in_max, long out_min, long out_max);

class HardwareSerial : public Stream {
  public:
    void begin(unsigned long baud = 115200, uint32_t config = 0, int8_t rx = -1, int8_t tx = -1) { (void)baud; (void)config; (void)rx; (void)tx; }
    void end() {}
    int available() override { return 0; }
    int read() override { return -1; }
    int peek() override { return -1; }
    void flush() override {}
    size_t write(uint8_t c) override { return write(&c, 1); }
    size_t write(const uint8_t *buffer, size_t size) override;
    using Print::write;
    void setDebugOutput(bool) {}
    operator bool() const { return true; }
};
extern HardwareSerial Serial;

class EspClass {
  public:
    uint32_t getFreeHeap() { return 256 * 1024; }
    uint32_t getHeapSize() { return 320 * 1024; }
    uint32_t getMaxAllocHeap() { return 128 * 1024; }
    uint32_t getFreePsram() { return 8u * 1024 * 1024; }
    uint32_t getPsramSize() { return 8u * 1024 * 1024; }
    uint32_t getMaxAllocPsram() { return 4u * 1024 * 1024; }
    void restart() { emu_deep_sleep(); }
};
extern EspClass ESP;
