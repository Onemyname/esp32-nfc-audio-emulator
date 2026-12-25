// Runtime behind the stub headers: virtual time, co-operative tasks, pins,
// serial, I2C, the SD folder, key-value storage and the I2S driver.
#include <condition_variable>
#include <cstdarg>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "Arduino.h"
#include "FFat.h"
#include "Preferences.h"
#include "SD.h"
#include "SD_MMC.h"
#include "SPI.h"
#include "WiFi.h"
#include "Wire.h"
#include "driver/i2s_std.h"
#include "esp_dsp.h"

void setup();
void loop();

namespace {

struct DeepSleep {};
struct Stopped {};

// ---- co-operative scheduler: exactly one thread owns the baton ----
struct Task {
    int id;
    TaskFunction_t fn;
    void *arg;
    uint64_t wake_us;
    bool done = false;
    std::thread thread;
};
struct Pending { int kind; std::string text; int64_t a, b, c; };

// Globals of the sketch are constructed while the library loads, before emu_init()
// and in an unknown order relative to this file: the state lives in a function
// static, and what the constructors report is kept until the callbacks exist.
struct Runtime {
    emu_callbacks_t cb{};
    std::string sd_root;
    uint64_t now_us = 0;
    volatile bool stop = false;
    std::map<std::string, int32_t> prefs;
    std::mutex mutex;
    std::condition_variable cv;
    int current = 0;               // 0 = the thread that called emu_setup / emu_loop
    std::vector<Task *> tasks;     // index = id - 1
    std::vector<Pending> pending;
    uint64_t underruns = 0;
    bool dead = false;             // after emu_shutdown(): nothing waits, nothing calls back
    Runtime();
};
Runtime &R() {
    static Runtime *r = new Runtime;
    return *r;
}
Runtime::Runtime() {
    cb.advance_us = [](uint32_t) {};
    cb.i2c_write = [](uint8_t, const uint8_t *, uint32_t) { return 0; };
    cb.i2c_read = [](uint8_t, uint8_t *, uint32_t) { return 0; };
    cb.gpio_write = [](int pin, int level) { R().pending.push_back({0, "", pin, level, 0}); };
    cb.gpio_read = [](int) { return 1; };
    cb.analog_millivolts = [](int) { return 0; };
    cb.serial_write = [](const uint8_t *d, uint32_t n) { R().pending.push_back({1, std::string((const char *)d, n), 0, 0, 0}); };
    cb.i2s_write = [](const int32_t *, uint32_t, uint32_t, uint32_t) {};
    cb.i2s_state = [](int on, uint32_t rate, uint32_t bits) { R().pending.push_back({2, "", on, rate, bits}); };
    cb.event = [](const char *name, int64_t value) { R().pending.push_back({3, name, value, 0, 0}); };
}
thread_local int tl_id = 0;

void switch_to(int id) {
    if (R().dead) return;
    std::unique_lock<std::mutex> lock(R().mutex);
    int self = tl_id;
    R().current = id;
    R().cv.notify_all();
    R().cv.wait(lock, [&] { return R().current == self; });
}

void run_ready_tasks() {
    for (size_t i = 0; i < R().tasks.size(); i++) {
        Task *t = R().tasks[i];
        if (!t->done && t->wake_us <= R().now_us) switch_to(t->id);
    }
}

void task_main(Task *t) {
    tl_id = t->id;
    {
        std::unique_lock<std::mutex> lock(R().mutex);
        R().cv.wait(lock, [&] { return R().current == t->id; });
    }
    t->fn(t->arg);
    t->done = true;
    for (;;) switch_to(0);
}

Task *create_task(TaskFunction_t fn, void *arg) {
    Task *t = new Task{(int)R().tasks.size() + 1, fn, arg, R().now_us};
    R().tasks.push_back(t);
    t->thread = std::thread(task_main, t);
    t->thread.detach();
    return t;
}

}  // namespace

// ---- time ----
static void i2s_drain_all();
static void emu_time_moved() { i2s_drain_all(); }
uint64_t emu_now_us() { return R().now_us; }
const emu_callbacks_t &emu_cb() { return R().cb; }
const char *emu_sd_root() { return R().sd_root.c_str(); }
void emu_deep_sleep() {
    R().cb.event("deep_sleep", 1);
    throw DeepSleep{};
}

void emu_sleep_us(uint64_t us) {
    if (R().dead) return;
    if (tl_id != 0) {                       // a task: sleep until the main thread has moved the time
        Task *t = R().tasks[tl_id - 1];
        t->wake_us = R().now_us + (us < 1000 ? 1000 : us);
        switch_to(0);
        return;
    }
    while (us > 0) {
        if (R().stop) throw Stopped{};
        uint32_t step = (uint32_t)(us > 1000 ? 1000 : us);
        R().cb.advance_us(step);
        R().now_us += step;
        us -= step;
        emu_time_moved();
        run_ready_tasks();
    }
    if (R().stop) throw Stopped{};
}

unsigned long millis() { return (unsigned long)(R().now_us / 1000); }
unsigned long micros() { return (unsigned long)R().now_us; }
void delay(uint32_t ms) { emu_sleep_us((uint64_t)ms * 1000); }
void delayMicroseconds(uint32_t us) { if (tl_id == 0) emu_sleep_us(us); }
void yield() {}

// ---- FreeRTOS ----
struct emu_task { Task *t; };
struct emu_sem { int count; int max; bool recursive; int owner; int depth; };

BaseType_t xTaskCreatePinnedToCore(TaskFunction_t fn, const char *, uint32_t, void *arg, UBaseType_t, TaskHandle_t *handle, BaseType_t) {
    Task *t = create_task(fn, arg);
    if (handle) *handle = new emu_task{t};
    return pdPASS;
}
BaseType_t xTaskCreate(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, UBaseType_t prio, TaskHandle_t *handle) {
    return xTaskCreatePinnedToCore(fn, name, stack, arg, prio, handle, 0);
}
TaskHandle_t xTaskCreateStaticPinnedToCore(TaskFunction_t fn, const char *, uint32_t, void *arg, UBaseType_t, StackType_t *, StaticTask_t *, BaseType_t) {
    return new emu_task{create_task(fn, arg)};
}
void vTaskDelay(TickType_t ticks) { emu_sleep_us((uint64_t)ticks * 1000); }
void vTaskDelete(TaskHandle_t task) {
    Task *t = task ? task->t : (tl_id ? R().tasks[tl_id - 1] : nullptr);
    if (!t) return;
    t->done = true;
    if (t->id == tl_id) while (!R().dead) switch_to(0);
}
TickType_t xTaskGetTickCount(void) { return (TickType_t)(R().now_us / 1000); }
UBaseType_t uxTaskGetStackHighWaterMark(TaskHandle_t) { return 4096; }
TaskHandle_t xTaskGetCurrentTaskHandle(void) { return nullptr; }
BaseType_t xPortGetCoreID(void) { return 1; }

SemaphoreHandle_t xSemaphoreCreateMutex(void) { return new emu_sem{1, 1, false, -1, 0}; }
SemaphoreHandle_t xSemaphoreCreateRecursiveMutex(void) { return new emu_sem{1, 1, true, -1, 0}; }
SemaphoreHandle_t xSemaphoreCreateBinary(void) { return new emu_sem{0, 1, false, -1, 0}; }
BaseType_t xSemaphoreTake(SemaphoreHandle_t sem, TickType_t ticks) {
    if (!sem) return pdFALSE;
    if (R().dead) return pdTRUE;
    for (;;) {
        if (sem->recursive && sem->owner == tl_id && sem->depth > 0) { sem->depth++; return pdTRUE; }
        if (sem->count > 0) { sem->count--; sem->owner = tl_id; sem->depth = 1; return pdTRUE; }
        if (ticks == 0) return pdFALSE;
        if (ticks != portMAX_DELAY) ticks--;
        emu_sleep_us(1000);                 // lets the holder run
    }
}
BaseType_t xSemaphoreGive(SemaphoreHandle_t sem) {
    if (!sem) return pdFALSE;
    if (sem->recursive && sem->depth > 1) { sem->depth--; return pdTRUE; }
    if (sem->count >= sem->max) return pdFALSE;
    sem->count++; sem->owner = -1; sem->depth = 0;
    return pdTRUE;
}
BaseType_t xSemaphoreTakeRecursive(SemaphoreHandle_t sem, TickType_t ticks) { if (sem) sem->recursive = true; return xSemaphoreTake(sem, ticks); }
BaseType_t xSemaphoreGiveRecursive(SemaphoreHandle_t sem) { return xSemaphoreGive(sem); }
void vSemaphoreDelete(SemaphoreHandle_t sem) { delete sem; }

// ---- pins, ADC, serial, logging ----
void pinMode(uint8_t pin, uint8_t mode) { R().cb.event("pin_mode", ((int64_t)pin << 8) | mode); }
void digitalWrite(uint8_t pin, uint8_t level) { R().cb.gpio_write(pin, level ? 1 : 0); }
int digitalRead(uint8_t pin) { return R().cb.gpio_read(pin) ? HIGH : LOW; }
uint32_t analogReadMilliVolts(uint8_t pin) { return (uint32_t)R().cb.analog_millivolts(pin); }
uint16_t analogRead(uint8_t pin) { return (uint16_t)(R().cb.analog_millivolts(pin) * 4095 / 3300); }
long random(long howbig) { return howbig > 0 ? rand() % howbig : 0; }
long random(long howsmall, long howbig) { return howsmall + random(howbig - howsmall); }
long map(long x, long in_min, long in_max, long out_min, long out_max) { return (x - in_min) * (out_max - out_min) / (in_max - in_min) + out_min; }

HardwareSerial Serial;
EspClass ESP;
WiFiClass WiFi;
SPIClass SPI;
size_t HardwareSerial::write(const uint8_t *buffer, size_t size) { R().cb.serial_write(buffer, (uint32_t)size); return size; }

void emu_log(char level, const char *fmt, ...) {
    char text[512];
    int n = snprintf(text, sizeof(text), "[%c] ", level);
    va_list args;
    va_start(args, fmt);
    n += vsnprintf(text + n, sizeof(text) - n - 2, fmt, args);
    va_end(args);
    if (n > (int)sizeof(text) - 2) n = sizeof(text) - 2;
    text[n++] = '\n';
    R().cb.serial_write((const uint8_t *)text, (uint32_t)n);
}

// ---- I2C ----
TwoWire Wire(0);
TwoWire Wire1(1);
static void i2c_bus_time(uint32_t clock, size_t bytes) { emu_sleep_us((uint64_t)(bytes + 1) * 9 * 1000000 / clock); }
bool TwoWire::begin(int, int, uint32_t frequency) { if (frequency) _clock = frequency; return true; }
size_t TwoWire::write(uint8_t c) { if (_txLength < sizeof(_tx)) { _tx[_txLength++] = c; return 1; } return 0; }
size_t TwoWire::write(const uint8_t *data, size_t len) { size_t n = 0; while (n < len && write(data[n])) n++; return n; }
uint8_t TwoWire::endTransmission(bool) {
    int ack = R().cb.i2c_write(_txAddress, _tx, (uint32_t)_txLength);
    i2c_bus_time(_clock, ack ? _txLength : 0);
    _txLength = 0;
    return ack ? 0 : 2;                     // 2 = address not acknowledged
}
size_t TwoWire::requestFrom(uint8_t address, size_t len, bool) {
    if (len > sizeof(_rx)) len = sizeof(_rx);
    int ack = R().cb.i2c_read(address, _rx, (uint32_t)len);
    _rxIndex = 0;
    _rxLength = ack ? len : 0;
    i2c_bus_time(_clock, _rxLength);
    return _rxLength;
}

// ---- I2S: a transmitter with the DMA buffer of the real driver ----
// Written frames wait in a queue as long as the DMA buffers are, leave it at the sample
// rate, and only then reach the DAC emulator.  Disabling the channel drops what is
// still queued, as the driver does; an empty queue is an underrun (the line carries zeros).
struct emu_i2s_channel {
    bool enabled = false;
    uint32_t rate = 44100, slot_bits = 32, capacity = 6 * 240;
    std::vector<int32_t> queue;     // left, right, left, right ...
    size_t head = 0;                // index of the first queued word
    double credit = 0;              // fraction of a frame carried between steps
    uint64_t updated_us = 0;
    bool had_data = false;
    size_t zeros = 0;               // zero frames sent and not yet reported
    size_t queued() const { return (queue.size() - head) / 2; }
};
static std::vector<emu_i2s_channel *> &i2s_channels() {
    static std::vector<emu_i2s_channel *> *list = new std::vector<emu_i2s_channel *>;
    return *list;
}
static void i2s_flush_zeros(emu_i2s_channel *c) {      // frames == NULL means zero frames
    if (c->zeros) R().cb.i2s_write(nullptr, (uint32_t)c->zeros, c->rate, c->slot_bits);
    c->zeros = 0;
}
static void i2s_drain(emu_i2s_channel *c) {
    uint64_t now = R().now_us;
    if (!c->enabled) { c->updated_us = now; return; }
    c->credit += (double)(now - c->updated_us) * c->rate / 1e6;
    c->updated_us = now;
    size_t due = (size_t)c->credit;
    c->credit -= due;
    size_t n = due < c->queued() ? due : c->queued();
    if (n) {
        i2s_flush_zeros(c);
        R().cb.i2s_write(c->queue.data() + c->head, (uint32_t)n, c->rate, c->slot_bits);
        c->head += 2 * n;
        if (c->head == c->queue.size()) { c->queue.clear(); c->head = 0; }
    }
    if (due > n) {                  // nothing to send: the line carries zeros
        if (c->had_data) { R().underruns++; c->had_data = false; }
        c->zeros += due - n;
        if (c->zeros >= c->rate) i2s_flush_zeros(c);
    }
}
static void i2s_drain_all() {
    for (emu_i2s_channel *c : i2s_channels()) i2s_drain(c);
}
static void i2s_report(emu_i2s_channel *c) { R().cb.i2s_state(c->enabled, c->rate, c->slot_bits); }
esp_err_t i2s_new_channel(const i2s_chan_config_t *cfg, i2s_chan_handle_t *tx, i2s_chan_handle_t *rx) {
    emu_i2s_channel *c = new emu_i2s_channel;
    if (cfg && cfg->dma_desc_num && cfg->dma_frame_num) c->capacity = cfg->dma_desc_num * cfg->dma_frame_num;
    i2s_channels().push_back(c);
    if (tx) *tx = c;
    if (rx) *rx = nullptr;
    return ESP_OK;
}
esp_err_t i2s_del_channel(i2s_chan_handle_t h) {
    auto &list = i2s_channels();
    list.erase(std::remove(list.begin(), list.end(), h), list.end());
    delete h;
    return ESP_OK;
}
esp_err_t i2s_channel_init_std_mode(i2s_chan_handle_t h, const i2s_std_config_t *cfg) {
    if (!h || !cfg) return ESP_ERR_INVALID_ARG;
    h->rate = cfg->clk_cfg.sample_rate_hz ? cfg->clk_cfg.sample_rate_hz : 44100;
    h->slot_bits = cfg->slot_cfg.slot_bit_width ? (uint32_t)cfg->slot_cfg.slot_bit_width : (uint32_t)cfg->slot_cfg.data_bit_width;
    R().cb.event("i2s_philips", cfg->slot_cfg.bit_shift ? 1 : 0);
    return ESP_OK;
}
esp_err_t i2s_channel_reconfig_std_clock(i2s_chan_handle_t h, const i2s_std_clk_config_t *cfg) {
    if (!h || !cfg) return ESP_ERR_INVALID_ARG;
    if (h->enabled) return ESP_ERR_INVALID_STATE;
    if (cfg->sample_rate_hz) h->rate = cfg->sample_rate_hz;
    return ESP_OK;
}
esp_err_t i2s_channel_reconfig_std_slot(i2s_chan_handle_t h, const i2s_std_slot_config_t *cfg) {
    if (!h || !cfg) return ESP_ERR_INVALID_ARG;
    if (h->enabled) return ESP_ERR_INVALID_STATE;
    h->slot_bits = cfg->slot_bit_width ? (uint32_t)cfg->slot_bit_width : (uint32_t)cfg->data_bit_width;
    R().cb.event("i2s_philips", cfg->bit_shift ? 1 : 0);
    return ESP_OK;
}
esp_err_t i2s_channel_reconfig_std_gpio(i2s_chan_handle_t h, const i2s_std_gpio_config_t *cfg) {
    if (!h || !cfg) return ESP_ERR_INVALID_ARG;
    R().cb.event("i2s_pin_bclk", cfg->bclk); R().cb.event("i2s_pin_ws", cfg->ws); R().cb.event("i2s_pin_dout", cfg->dout);
    return ESP_OK;
}
esp_err_t i2s_channel_enable(i2s_chan_handle_t h) {
    if (!h) return ESP_ERR_INVALID_ARG;
    if (h->enabled) return ESP_ERR_INVALID_STATE;
    h->enabled = true; h->credit = 0; h->updated_us = R().now_us; h->had_data = false;
    i2s_report(h);
    return ESP_OK;
}
esp_err_t i2s_channel_disable(i2s_chan_handle_t h) {
    if (!h) return ESP_ERR_INVALID_ARG;
    if (!h->enabled) return ESP_ERR_INVALID_STATE;
    i2s_drain(h);
    i2s_flush_zeros(h);
    if (h->queued()) R().cb.event("i2s_frames_dropped", (int64_t)h->queued());
    h->queue.clear(); h->head = 0;
    h->enabled = false;
    i2s_report(h);
    return ESP_OK;
}
esp_err_t i2s_channel_write(i2s_chan_handle_t h, const void *src, size_t size, size_t *written, uint32_t timeout_ms) {
    if (written) *written = 0;
    if (!h || !src) return ESP_ERR_INVALID_ARG;
    if (!h->enabled) return ESP_ERR_INVALID_STATE;
    const size_t frame_bytes = 2 * h->slot_bits / 8;
    if (h->slot_bits != 32) return ESP_ERR_INVALID_ARG;      // only 32-bit slots are implemented
    size_t frames = size / frame_bytes, done = 0;
    for (;;) {
        i2s_drain(h);
        size_t space = h->queued() >= h->capacity ? 0 : h->capacity - h->queued();
        size_t n = frames - done < space ? frames - done : space;
        if (n) {
            const int32_t *words = (const int32_t *)((const uint8_t *)src + done * frame_bytes);
            h->queue.insert(h->queue.end(), words, words + 2 * n);
            h->had_data = true; done += n;
        }
        if (done == frames || timeout_ms == 0 || R().dead) break;
        timeout_ms--;
        emu_sleep_us(1000);
    }
    if (written) *written = done * frame_bytes;
    return done == frames ? ESP_OK : ESP_ERR_TIMEOUT;
}
esp_err_t i2s_channel_preload_data(i2s_chan_handle_t h, const void *src, size_t size, size_t *loaded) {
    if (loaded) *loaded = size;
    (void)h; (void)src;
    return ESP_OK;
}

// ---- esp-dsp ----
static esp_err_t biquad(float *c, float b0, float b1, float b2, float a0, float a1, float a2) {
    c[0] = b0 / a0; c[1] = b1 / a0; c[2] = b2 / a0; c[3] = a1 / a0; c[4] = a2 / a0;
    return ESP_OK;
}
esp_err_t dsps_biquad_gen_lpf_f32(float *c, float f, float q) {
    float w = 2 * (float)M_PI * f, s = sinf(w), co = cosf(w), al = s / (2 * q);
    return biquad(c, (1 - co) / 2, 1 - co, (1 - co) / 2, 1 + al, -2 * co, 1 - al);
}
esp_err_t dsps_biquad_gen_hpf_f32(float *c, float f, float q) {
    float w = 2 * (float)M_PI * f, s = sinf(w), co = cosf(w), al = s / (2 * q);
    return biquad(c, (1 + co) / 2, -(1 + co), (1 + co) / 2, 1 + al, -2 * co, 1 - al);
}
esp_err_t dsps_biquad_gen_peakingEQ_f32(float *c, float f, float q) {
    float w = 2 * (float)M_PI * f, s = sinf(w), co = cosf(w), al = s / (2 * q);
    return biquad(c, al, 0, -al, 1 + al, -2 * co, 1 - al);
}
esp_err_t dsps_biquad_gen_lowShelf_f32(float *c, float f, float gain, float q) {
    float A = powf(10, gain / 40), w = 2 * (float)M_PI * f, s = sinf(w), co = cosf(w), al = s / (2 * q), r = 2 * sqrtf(A) * al;
    return biquad(c, A * ((A + 1) - (A - 1) * co + r), 2 * A * ((A - 1) - (A + 1) * co), A * ((A + 1) - (A - 1) * co - r),
                  (A + 1) + (A - 1) * co + r, -2 * ((A - 1) + (A + 1) * co), (A + 1) + (A - 1) * co - r);
}
esp_err_t dsps_biquad_gen_highShelf_f32(float *c, float f, float gain, float q) {
    float A = powf(10, gain / 40), w = 2 * (float)M_PI * f, s = sinf(w), co = cosf(w), al = s / (2 * q), r = 2 * sqrtf(A) * al;
    return biquad(c, A * ((A + 1) + (A - 1) * co + r), -2 * A * ((A - 1) + (A + 1) * co), A * ((A + 1) + (A - 1) * co - r),
                  (A + 1) - (A - 1) * co + r, 2 * ((A - 1) - (A + 1) * co), (A + 1) - (A - 1) * co - r);
}
esp_err_t dsps_biquad_f32(const float *in, float *out, int len, float *c, float *w) {
    for (int i = 0; i < len; i++) {
        float d0 = in[i] - c[3] * w[0] - c[4] * w[1];
        out[i] = c[0] * d0 + c[1] * w[0] + c[2] * w[1];
        w[1] = w[0]; w[0] = d0;
    }
    return ESP_OK;
}
esp_err_t dsps_biquad_sf32(const float *in, float *out, int len, float *c, float *w) {
    for (int i = 0; i < len; i++) {
        for (int ch = 0; ch < 2; ch++) {
            float *s = w + 2 * ch;
            float d0 = in[2 * i + ch] - c[3] * s[0] - c[4] * s[1];
            out[2 * i + ch] = c[0] * d0 + c[1] * s[0] + c[2] * s[1];
            s[1] = s[0]; s[0] = d0;
        }
    }
    return ESP_OK;
}
esp_err_t dsps_fft2r_init_fc32(float *, int) { return ESP_OK; }
esp_err_t dsps_fft2r_fc32(float *, int) { return ESP_OK; }
esp_err_t dsps_bit_rev_fc32(float *, int) { return ESP_OK; }
esp_err_t dsps_cplx2reC_fc32(float *, int) { return ESP_OK; }
esp_err_t dsps_cplx2re_fc32(float *, int) { return ESP_OK; }

// ---- entry points for Python ----
extern "C" {

void emu_init(const emu_callbacks_t *callbacks, const char *sd_root) {
    R().cb = *callbacks;
    R().sd_root = sd_root ? sd_root : "";
    for (const Pending &p : R().pending) {
        if (p.kind == 0) R().cb.gpio_write((int)p.a, (int)p.b);
        if (p.kind == 1) R().cb.serial_write((const uint8_t *)p.text.data(), (uint32_t)p.text.size());
        if (p.kind == 2) R().cb.i2s_state((int)p.a, (uint32_t)p.b, (uint32_t)p.c);
        if (p.kind == 3) R().cb.event(p.text.c_str(), p.a);
    }
    R().pending.clear();
}
void emu_prefs_put_int(const char *ns, const char *key, int32_t value) { R().prefs[std::string(ns) + "/" + key] = value; }
int32_t emu_prefs_get_int(const char *ns, const char *key, int32_t fallback) {
    auto it = R().prefs.find(std::string(ns) + "/" + key);
    return it == R().prefs.end() ? fallback : it->second;
}
static int guarded(void (*fn)()) {
    try {
        fn();
        return EMU_OK;
    } catch (const DeepSleep &) {
        return EMU_DEEP_SLEEP;
    } catch (const Stopped &) {
        return EMU_STOPPED;
    }
}
int emu_setup(void) { return guarded(setup); }
int emu_loop(void) { return guarded(loop); }
void emu_stop(void) { R().stop = true; }
void emu_shutdown(void) {
    // Call before the process ends.  The destructors of the globals of the sketch run
    // when the library unloads and may wait for a task that no longer runs.
    R().dead = true;
    R().cb.advance_us = [](uint32_t) {};
    R().cb.i2c_write = [](uint8_t, const uint8_t *, uint32_t) { return 0; };
    R().cb.i2c_read = [](uint8_t, uint8_t *, uint32_t) { return 0; };
    R().cb.gpio_write = [](int, int) {};
    R().cb.gpio_read = [](int) { return 1; };
    R().cb.analog_millivolts = [](int) { return 0; };
    R().cb.serial_write = [](const uint8_t *, uint32_t) {};
    R().cb.i2s_write = [](const int32_t *, uint32_t, uint32_t, uint32_t) {};
    R().cb.i2s_state = [](int, uint32_t, uint32_t) {};
    R().cb.event = [](const char *, int64_t) {};
}
uint64_t emu_i2s_underruns(void) { return R().underruns; }

}  // extern "C"

// ---- number formatting that newlib has and the host C library may not ----
extern "C" {
static char *emu_utoa(unsigned long long value, char *s, int radix, bool negative) {
    char buf[70];
    int n = 0;
    if (radix < 2 || radix > 36) { s[0] = 0; return s; }
    do { int d = (int)(value % radix); buf[n++] = (char)(d < 10 ? '0' + d : 'a' + d - 10); value /= radix; } while (value);
    char *p = s;
    if (negative) *p++ = '-';
    while (n) *p++ = buf[--n];
    *p = 0;
    return s;
}
char *utoa(unsigned int value, char *s, int radix) { return emu_utoa(value, s, radix, false); }
#ifndef _WIN32
char *ultoa(unsigned long value, char *s, int radix) { return emu_utoa(value, s, radix, false); }
char *ltoa(long value, char *s, int radix) {
    bool neg = radix == 10 && value < 0;
    return emu_utoa(neg ? 0ULL - (unsigned long long)value : (unsigned long)value, s, radix, neg);
}
char *itoa(int value, char *s, int radix) {
    bool neg = radix == 10 && value < 0;
    return emu_utoa(neg ? 0ULL - (unsigned long long)value : (unsigned int)value, s, radix, neg);
}
#endif
}
