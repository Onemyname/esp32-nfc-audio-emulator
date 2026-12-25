#pragma once
#include <stdio.h>
void emu_log(char level, const char *fmt, ...);
#define log_e(fmt, ...) emu_log('E', fmt, ##__VA_ARGS__)
#define log_w(fmt, ...) emu_log('W', fmt, ##__VA_ARGS__)
#define log_i(fmt, ...) do { } while (0)
#define log_d(fmt, ...) do { } while (0)
#define log_v(fmt, ...) do { } while (0)
#define log_n(fmt, ...) emu_log('N', fmt, ##__VA_ARGS__)
#define ARDUHAL_LOG_LEVEL 0
#define CORE_DEBUG_LEVEL 0
