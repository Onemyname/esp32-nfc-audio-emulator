// Bridge between the firmware built for the host and the Python emulators.
#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    void (*advance_us)(uint32_t us);                                   // virtual time moves on
    int (*i2c_write)(uint8_t addr, const uint8_t *data, uint32_t len); // 1 = acknowledged
    int (*i2c_read)(uint8_t addr, uint8_t *data, uint32_t len);        // 1 = acknowledged
    void (*gpio_write)(int pin, int level);
    int (*gpio_read)(int pin);
    int (*analog_millivolts)(int pin);
    void (*serial_write)(const uint8_t *data, uint32_t len);
    // frames that have left the transmitter; frames == NULL: that many zero frames (nothing was written in time)
    void (*i2s_write)(const int32_t *frames, uint32_t frame_count, uint32_t sample_rate, uint32_t slot_bits);
    void (*i2s_state)(int enabled, uint32_t sample_rate, uint32_t slot_bits);
    void (*event)(const char *name, int64_t value);                    // deep sleep, pin modes, ...
} emu_callbacks_t;

#define EMU_OK 0
#define EMU_DEEP_SLEEP 1
#define EMU_STOPPED 2

#if defined(_WIN32)
#define EMU_API __declspec(dllexport)
#else
#define EMU_API __attribute__((visibility("default")))
#endif

EMU_API void emu_init(const emu_callbacks_t *callbacks, const char *sd_root);
EMU_API void emu_prefs_put_int(const char *ns, const char *key, int32_t value);
EMU_API int32_t emu_prefs_get_int(const char *ns, const char *key, int32_t fallback);
EMU_API int emu_setup(void);          // runs setup() of the sketch
EMU_API int emu_loop(void);           // runs loop() once
EMU_API void emu_stop(void);          // makes the running setup()/loop() return EMU_STOPPED
EMU_API void emu_shutdown(void);      // call before the process ends: makes the runtime inert
EMU_API uint64_t emu_i2s_underruns(void);

#ifdef __cplusplus
}
// used by the stub headers
uint64_t emu_now_us();
void emu_sleep_us(uint64_t us);
const emu_callbacks_t &emu_cb();
const char *emu_sd_root();
[[noreturn]] void emu_deep_sleep();
#endif
