#pragma once
#include "Arduino.h"
// Key-value storage kept in memory; the Python side can preset and read values.
class Preferences {
  public:
    bool begin(const char *name, bool readOnly = false, const char *partition = nullptr) { (void)readOnly; (void)partition; _ns = name; return true; }
    void end() {}
    size_t putInt(const char *key, int32_t value) { emu_prefs_put_int(_ns.c_str(), key, value); return 4; }
    int32_t getInt(const char *key, int32_t fallback = 0) { return emu_prefs_get_int(_ns.c_str(), key, fallback); }
    size_t putUInt(const char *key, uint32_t value) { return putInt(key, (int32_t)value); }
    uint32_t getUInt(const char *key, uint32_t fallback = 0) { return (uint32_t)getInt(key, (int32_t)fallback); }
    size_t putUChar(const char *key, uint8_t value) { return putInt(key, value); }
    uint8_t getUChar(const char *key, uint8_t fallback = 0) { return (uint8_t)getInt(key, fallback); }
    size_t putBool(const char *key, bool value) { return putInt(key, value); }
    bool getBool(const char *key, bool fallback = false) { return getInt(key, fallback) != 0; }
  private:
    String _ns;
};
