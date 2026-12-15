#pragma once

#include <stdbool.h>
#include <stdint.h>

void tft_ui_init(void);
void tft_ui_set_power(bool on);
void tft_ui_set_status(const char *wifi_text, const char *ws_text, int volume_pct, bool muted);
void tft_ui_set_qr(const char *text);
void tft_ui_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
