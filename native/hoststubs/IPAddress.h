#pragma once
#include "Arduino.h"
class IPAddress : public Printable {
  public:
    IPAddress() {}
    IPAddress(uint8_t a, uint8_t b, uint8_t c, uint8_t d) { _b[0] = a; _b[1] = b; _b[2] = c; _b[3] = d; }
    IPAddress(uint32_t v) { memcpy(_b, &v, 4); }
    operator uint32_t() const { uint32_t v; memcpy(&v, _b, 4); return v; }
    uint8_t operator[](int i) const { return _b[i]; }
    uint8_t *raw_address() { return _b; }
    size_t printTo(Print &p) const override { return p.printf("%u.%u.%u.%u", _b[0], _b[1], _b[2], _b[3]); }
    String toString() const { char s[20]; snprintf(s, sizeof(s), "%u.%u.%u.%u", _b[0], _b[1], _b[2], _b[3]); return String(s); }
  private:
    uint8_t _b[4] = {0, 0, 0, 0};
};
