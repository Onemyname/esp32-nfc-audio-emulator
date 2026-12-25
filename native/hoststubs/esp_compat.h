// The small part of ESP-IDF that the sketch and the libraries touch.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <stdio.h>
#include "emu.h"

typedef int esp_err_t;
#define ESP_OK 0
#define ESP_FAIL -1
#define ESP_ERR_NO_MEM 0x101
#define ESP_ERR_INVALID_ARG 0x102
#define ESP_ERR_INVALID_STATE 0x103
#define ESP_ERR_TIMEOUT 0x107

#define IRAM_ATTR
#ifndef __unused
#define __unused __attribute__((unused))
#endif
#define DRAM_ATTR
#define RTC_DATA_ATTR
#define ESP_IDF_VERSION_MAJOR 5
#define ESP_IDF_VERSION_MINOR 5
// The P4 branches of the libraries are plain C; the ESP32/S3 ones use Xtensa assembler.
#define CONFIG_IDF_TARGET_ESP32P4 1
#define ESP32 1
#define ARDUINO_ARCH_ESP32 1
#define ARDUINO 10812

typedef int gpio_num_t;
#define GPIO_NUM_NC (-1)

#define MALLOC_CAP_SPIRAM 1
#define MALLOC_CAP_INTERNAL 2
#define MALLOC_CAP_8BIT 4
#define MALLOC_CAP_DEFAULT 8
static inline void *heap_caps_malloc(size_t n, uint32_t) { return malloc(n); }
static inline void *heap_caps_calloc(size_t a, size_t b, uint32_t) { return calloc(a, b); }
static inline void *heap_caps_realloc(void *p, size_t n, uint32_t) { return realloc(p, n); }
static inline void *heap_caps_aligned_alloc(size_t, size_t n, uint32_t) { return malloc(n); }
static inline void *heap_caps_aligned_calloc(size_t, size_t a, size_t b, uint32_t) { return calloc(a, b); }
static inline void heap_caps_free(void *p) { free(p); }
static inline size_t heap_caps_get_free_size(uint32_t) { return 8u * 1024 * 1024; }
static inline size_t heap_caps_get_largest_free_block(uint32_t) { return 4u * 1024 * 1024; }
static inline bool heap_caps_check_integrity_all(bool) { return true; }
static inline void *ps_malloc(size_t n) { return malloc(n); }
static inline void *ps_calloc(size_t a, size_t b) { return calloc(a, b); }
static inline void *ps_realloc(void *p, size_t n) { return realloc(p, n); }
static inline bool psramFound() { return true; }
static inline bool psramInit() { return true; }

static inline int64_t esp_timer_get_time() { return (int64_t)emu_now_us(); }
static inline uint32_t esp_random() { return (uint32_t)rand(); }

// deep sleep and pin hold: recorded as events
typedef enum { ESP_EXT1_WAKEUP_ANY_LOW = 0, ESP_EXT1_WAKEUP_ANY_HIGH = 1 } esp_sleep_ext1_wakeup_mode_t;
static inline esp_err_t esp_sleep_enable_ext1_wakeup(uint64_t mask, esp_sleep_ext1_wakeup_mode_t) { emu_cb().event("ext1_wakeup_mask", (int64_t)mask); return ESP_OK; }
[[noreturn]] static inline void esp_deep_sleep_start() { emu_deep_sleep(); }
static inline esp_err_t gpio_hold_en(gpio_num_t pin) { emu_cb().event("gpio_hold_en", pin); return ESP_OK; }
static inline esp_err_t gpio_hold_dis(gpio_num_t pin) { emu_cb().event("gpio_hold_dis", pin); return ESP_OK; }
static inline void gpio_deep_sleep_hold_en() { emu_cb().event("deep_sleep_hold", 1); }
static inline void gpio_deep_sleep_hold_dis() { emu_cb().event("deep_sleep_hold", 0); }
static inline esp_err_t rtc_gpio_pullup_en(gpio_num_t pin) { emu_cb().event("rtc_pullup_en", pin); return ESP_OK; }
static inline esp_err_t rtc_gpio_pullup_dis(gpio_num_t pin) { emu_cb().event("rtc_pullup_dis", pin); return ESP_OK; }
static inline esp_err_t rtc_gpio_pulldown_en(gpio_num_t pin) { emu_cb().event("rtc_pulldown_en", pin); return ESP_OK; }
static inline esp_err_t rtc_gpio_pulldown_dis(gpio_num_t pin) { emu_cb().event("rtc_pulldown_dis", pin); return ESP_OK; }
