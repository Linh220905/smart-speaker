#include "tft_ui.h"
#include "board_config.h"

#include <driver/gpio.h>
#include <driver/spi_master.h>
#include <esp_attr.h>
#include <esp_lcd_panel_io.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_panel_vendor.h>
#include <esp_log.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <qrcode.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

static const char *TAG = "tft_ui";

// RGB565 colors (byte-swapped for SPI LCD little-endian)
static inline uint16_t rgb565(uint8_t r, uint8_t g, uint8_t b) {
    uint16_t c = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3);
    return (c >> 8) | (c << 8);
}

#define COL_BG      0x0000
#define COL_HDR_BG  rgb565(15, 23, 42)
#define COL_CYAN    rgb565(56, 189, 248)
#define COL_GREEN   rgb565(34, 197, 94)
#define COL_YELLOW  rgb565(250, 204, 21)
#define COL_RED     rgb565(239, 68, 68)
#define COL_WHITE   0xFFFF
#define COL_GRAY    rgb565(148, 163, 184)

#define PAD_X         12
#define MAX_LOG_LINES 10
#define MAX_LINE_LEN  36  // PAD_X (12) + 36*6 (216) + PAD_X (12) = 240px

static esp_lcd_panel_handle_t s_panel = NULL;
static SemaphoreHandle_t s_ui_lock = NULL;
static SemaphoreHandle_t s_dma_done = NULL;
DMA_ATTR static uint16_t s_line_buf[TFT_WIDTH * 16];

static bool IRAM_ATTR lcd_trans_done_cb(esp_lcd_panel_io_handle_t panel_io,
                                        esp_lcd_panel_io_event_data_t *edata,
                                        void *user_ctx) {
    BaseType_t woken = pdFALSE;
    if (s_dma_done) {
        xSemaphoreGiveFromISR(s_dma_done, &woken);
    }
    return woken == pdTRUE;
}

static inline void lcd_draw_bitmap_sync(int x1, int y1, int x2, int y2, const void *data) {
    if (!s_panel) return;
    if (esp_lcd_panel_draw_bitmap(s_panel, x1, y1, x2, y2, data) == ESP_OK && s_dma_done) {
        xSemaphoreTake(s_dma_done, portMAX_DELAY);
    }
}

static char s_wifi[40] = "WiFi: Waiting...";
static char s_ws[40] = "WS: Offline";
static int  s_vol = 80;
static bool s_muted = false;
static char s_logs[MAX_LOG_LINES][MAX_LINE_LEN + 1];
static int  s_log_count = 0;
static char s_qr_text[256] = {0};
static bool s_qr_drawn = false;

// Compact 5x7 ASCII font (0x20..0x7E)
static const uint8_t FONT5X7[][5] = {
    {0x00,0x00,0x00,0x00,0x00}, {0x00,0x00,0x5F,0x00,0x00}, {0x00,0x07,0x00,0x07,0x00}, {0x14,0x7F,0x14,0x7F,0x14},
    {0x24,0x2A,0x7F,0x2A,0x12}, {0x23,0x13,0x08,0x64,0x62}, {0x36,0x49,0x55,0x22,0x50}, {0x00,0x05,0x03,0x00,0x00},
    {0x00,0x1C,0x22,0x41,0x00}, {0x00,0x41,0x22,0x1C,0x00}, {0x14,0x08,0x3E,0x08,0x14}, {0x08,0x08,0x3E,0x08,0x08},
    {0x00,0x50,0x30,0x00,0x00}, {0x08,0x08,0x08,0x08,0x08}, {0x00,0x60,0x60,0x00,0x00}, {0x20,0x10,0x08,0x04,0x02},
    {0x3E,0x51,0x49,0x45,0x3E}, {0x00,0x42,0x7F,0x40,0x00}, {0x42,0x61,0x51,0x49,0x46}, {0x21,0x41,0x45,0x4B,0x31},
    {0x18,0x14,0x12,0x7F,0x10}, {0x27,0x45,0x45,0x45,0x39}, {0x3C,0x4A,0x49,0x49,0x30}, {0x01,0x71,0x09,0x05,0x03},
    {0x36,0x49,0x49,0x49,0x36}, {0x06,0x49,0x49,0x29,0x1E}, {0x00,0x36,0x36,0x00,0x00}, {0x00,0x56,0x36,0x00,0x00},
    {0x08,0x14,0x22,0x41,0x00}, {0x14,0x14,0x14,0x14,0x14}, {0x00,0x41,0x22,0x14,0x08}, {0x02,0x01,0x51,0x09,0x06},
    {0x32,0x49,0x79,0x41,0x3E}, {0x7E,0x11,0x11,0x11,0x7E}, {0x7F,0x49,0x49,0x49,0x36}, {0x3E,0x41,0x41,0x41,0x22},
    {0x7F,0x41,0x41,0x22,0x1C}, {0x7F,0x49,0x49,0x49,0x41}, {0x7F,0x09,0x09,0x09,0x01}, {0x3E,0x41,0x49,0x49,0x7A},
    {0x7F,0x08,0x08,0x08,0x7F}, {0x00,0x41,0x7F,0x41,0x00}, {0x20,0x40,0x41,0x3F,0x01}, {0x7F,0x08,0x14,0x22,0x41},
    {0x7F,0x40,0x40,0x40,0x40}, {0x7F,0x02,0x0C,0x02,0x7F}, {0x7F,0x04,0x08,0x10,0x7F}, {0x3E,0x41,0x41,0x41,0x3E},
    {0x7F,0x09,0x09,0x09,0x06}, {0x3E,0x41,0x51,0x21,0x5E}, {0x7F,0x09,0x19,0x29,0x46}, {0x46,0x49,0x49,0x49,0x31},
    {0x01,0x01,0x7F,0x01,0x01}, {0x3F,0x40,0x40,0x40,0x3F}, {0x1F,0x20,0x40,0x20,0x1F}, {0x3F,0x40,0x38,0x40,0x3F},
    {0x63,0x14,0x08,0x14,0x63}, {0x07,0x08,0x70,0x08,0x07}, {0x61,0x51,0x49,0x45,0x43}, {0x00,0x7F,0x41,0x41,0x00},
    {0x02,0x04,0x08,0x10,0x20}, {0x00,0x41,0x41,0x7F,0x00}, {0x04,0x02,0x01,0x02,0x04}, {0x40,0x40,0x40,0x40,0x40},
    {0x00,0x01,0x02,0x04,0x00}, {0x20,0x54,0x54,0x54,0x78}, {0x7F,0x48,0x44,0x44,0x38}, {0x38,0x44,0x44,0x44,0x20},
    {0x38,0x44,0x44,0x48,0x7F}, {0x38,0x54,0x54,0x54,0x18}, {0x08,0x7E,0x09,0x01,0x02}, {0x0C,0x52,0x52,0x52,0x3E},
    {0x7F,0x08,0x04,0x04,0x78}, {0x00,0x44,0x7D,0x40,0x00}, {0x20,0x40,0x44,0x3D,0x00}, {0x7F,0x10,0x28,0x44,0x00},
    {0x00,0x41,0x7F,0x40,0x00}, {0x7C,0x04,0x18,0x04,0x78}, {0x7C,0x08,0x04,0x04,0x78}, {0x38,0x44,0x44,0x44,0x38},
    {0x7C,0x14,0x14,0x14,0x08}, {0x08,0x14,0x14,0x18,0x7C}, {0x7C,0x08,0x04,0x04,0x08}, {0x48,0x54,0x54,0x54,0x20},
    {0x04,0x3F,0x44,0x40,0x20}, {0x3C,0x40,0x40,0x20,0x7C}, {0x1C,0x20,0x40,0x20,0x1C}, {0x3C,0x40,0x30,0x40,0x3C},
    {0x44,0x28,0x10,0x28,0x44}, {0x0C,0x50,0x50,0x50,0x3C}, {0x44,0x64,0x54,0x4C,0x44}, {0x00,0x08,0x36,0x41,0x00},
    {0x00,0x00,0x7F,0x00,0x00}, {0x00,0x41,0x36,0x08,0x00}, {0x10,0x08,0x08,0x10,0x08},
};

static void fill_rect(int x, int y, int w, int h, uint16_t color) {
    if (!s_panel || w <= 0 || h <= 0) return;
    int chunk_h = 16;
    for (int i = 0; i < w * chunk_h; i++) s_line_buf[i] = color;
    for (int yy = 0; yy < h; yy += chunk_h) {
        int rows = (h - yy < chunk_h) ? (h - yy) : chunk_h;
        lcd_draw_bitmap_sync(x, y + yy, x + w, y + yy + rows, s_line_buf);
    }
}

static void draw_text_line(int x, int y, const char *txt, uint16_t fg, uint16_t bg, int scale) {
    if (!s_panel || x < 0 || x >= TFT_WIDTH) return;
    int char_h = 8 * scale;
    int max_w = TFT_WIDTH - x - PAD_X;
    if (max_w <= 0) max_w = TFT_WIDTH - x;
    if (max_w <= 0 || char_h > 16) return;

    for (int i = 0; i < max_w * char_h; i++) s_line_buf[i] = bg;

    int cx = 0;
    for (const char *p = txt; *p && cx + 6 * scale <= max_w; p++) {
        uint8_t ch = (uint8_t)*p;
        if (ch < 0x20 || ch > 0x7E) ch = '?';
        const uint8_t *glyph = FONT5X7[ch - 0x20];
        for (int col = 0; col < 5; col++) {
            uint8_t bits = glyph[col];
            for (int row = 0; row < 7; row++) {
                if (bits & (1 << row)) {
                    for (int sy = 0; sy < scale; sy++) {
                        for (int sx = 0; sx < scale; sx++) {
                            int px = cx + col * scale + sx;
                            int py = row * scale + sy;
                            s_line_buf[py * max_w + px] = fg;
                        }
                    }
                }
            }
        }
        cx += 6 * scale;
    }
    lcd_draw_bitmap_sync(x, y, x + max_w, y + char_h, s_line_buf);
}

static void qr_draw_cb(esp_qrcode_handle_t qrcode) {
    int qr_size = esp_qrcode_get_size(qrcode);
    int total_mod = qr_size + 4; // 2-module quiet zone on each side
    int max_dim = (TFT_WIDTH < TFT_HEIGHT) ? TFT_WIDTH : TFT_HEIGHT;
    int scale = max_dim / total_mod;
    if (scale < 2) scale = 2;
    if (scale > 16) scale = 16;

    int total_px = total_mod * scale;
    if (total_px > TFT_WIDTH) return;
    int x0 = (TFT_WIDTH - total_px) / 2;
    int y0 = (TFT_HEIGHT - total_px) / 2;

    for (int qy = -2; qy < qr_size + 2; qy++) {
        for (int sy = 0; sy < scale; sy++) {
            uint16_t *row_ptr = &s_line_buf[sy * total_px];
            for (int qx = -2; qx < qr_size + 2; qx++) {
                bool dark = (qx >= 0 && qy >= 0 && qx < qr_size && qy < qr_size)
                            ? esp_qrcode_get_module(qrcode, qx, qy)
                            : false;
                uint16_t col = dark ? COL_BG : COL_WHITE;
                for (int sx = 0; sx < scale; sx++) {
                    row_ptr[(qx + 2) * scale + sx] = col;
                }
            }
        }
        lcd_draw_bitmap_sync(x0, y0 + (qy + 2) * scale,
                             x0 + total_px, y0 + (qy + 3) * scale,
                             s_line_buf);
    }
}

static void redraw_locked(void) {
    if (!s_panel) return;

    if (s_qr_text[0] != '\0') {
        if (s_qr_drawn) return;
        fill_rect(0, 0, TFT_WIDTH, TFT_HEIGHT, COL_WHITE);
        esp_qrcode_config_t qr_cfg = ESP_QRCODE_CONFIG_DEFAULT();
        qr_cfg.display_func = qr_draw_cb;
        qr_cfg.max_qrcode_version = 10;
        qr_cfg.qrcode_ecc_level = ESP_QRCODE_ECC_LOW;
        esp_qrcode_generate(&qr_cfg, s_qr_text);
        s_qr_drawn = true;
        return;
    }

    // Header block (y = 0..76)
    fill_rect(0, 0, TFT_WIDTH, 76, COL_HDR_BG);

    const char *title = "SMARTSPEAKER C3";
    int title_w = (int)strlen(title) * 6 * 2;
    int title_x = (TFT_WIDTH - title_w) / 2;
    if (title_x < PAD_X) title_x = PAD_X;
    draw_text_line(title_x, 8, title, COL_CYAN, COL_HDR_BG, 2);

    draw_text_line(PAD_X, 29, s_wifi, COL_WHITE, COL_HDR_BG, 1);
    draw_text_line(PAD_X, 43, s_ws, strstr(s_ws, "OK") ? COL_GREEN : COL_YELLOW, COL_HDR_BG, 1);

    char vol_line[24];
    snprintf(vol_line, sizeof(vol_line), "VOL:%3d%% [%s]", s_vol, s_muted ? "MUTE" : "ON");
    draw_text_line(PAD_X, 57, vol_line, s_muted ? COL_RED : COL_GREEN, COL_HDR_BG, 1);

    // Visual volume bar on the right (x = 120..228, y = 58..64)
    const int bar_x = 120;
    const int bar_w = TFT_WIDTH - PAD_X - bar_x;
    const int bar_y = 58;
    const int bar_h = 6;
    fill_rect(bar_x, bar_y, bar_w, bar_h, rgb565(30, 41, 59));
    int fill_w = s_muted ? 0 : (bar_w * s_vol) / 100;
    if (fill_w > 0) {
        fill_rect(bar_x, bar_y, fill_w, bar_h, COL_GREEN);
    }

    // Divider & Body area (y = 76..240)
    fill_rect(0, 76, TFT_WIDTH, 2, COL_CYAN);
    fill_rect(0, 78, TFT_WIDTH, TFT_HEIGHT - 78, COL_BG);

    for (int i = 0; i < s_log_count; i++) {
        uint16_t color = COL_GRAY;
        if (strstr(s_logs[i], "TTS:") || strstr(s_logs[i], "Nhan")) color = COL_GREEN;
        else if (strstr(s_logs[i], "ERR") || strstr(s_logs[i], "Fail")) color = COL_RED;
        else if (strstr(s_logs[i], "AP") || strstr(s_logs[i], "WiFi OK")) color = COL_YELLOW;
        draw_text_line(PAD_X, 86 + i * 15, s_logs[i], color, COL_BG, 1);
    }
}

void tft_ui_init(void) {
    s_ui_lock = xSemaphoreCreateMutex();
    s_dma_done = xSemaphoreCreateBinary();

    if (TFT_BLK_GPIO != GPIO_NUM_NC) {
        gpio_config_t bk_cfg = {
            .pin_bit_mask = (1ULL << TFT_BLK_GPIO),
            .mode = GPIO_MODE_OUTPUT,
        };
        gpio_config(&bk_cfg);
        gpio_set_level(TFT_BLK_GPIO, 1);
    }

    spi_bus_config_t buscfg = {
        .sclk_io_num = TFT_SCK_GPIO,
        .mosi_io_num = TFT_MOSI_GPIO,
        .miso_io_num = -1,
        .quadwp_io_num = -1,
        .quadhd_io_num = -1,
        .max_transfer_sz = TFT_WIDTH * 16 * sizeof(uint16_t),
    };
    ESP_ERROR_CHECK(spi_bus_initialize(TFT_SPI_HOST, &buscfg, SPI_DMA_CH_AUTO));

    esp_lcd_panel_io_handle_t io_handle = NULL;
    esp_lcd_panel_io_spi_config_t io_config = {
        .dc_gpio_num = TFT_DC_GPIO,
        .cs_gpio_num = TFT_CS_GPIO,
        .pclk_hz = 16 * 1000 * 1000,
        .lcd_cmd_bits = 8,
        .lcd_param_bits = 8,
        .spi_mode = 0,
        .trans_queue_depth = 10,
        .on_color_trans_done = lcd_trans_done_cb,
        .user_ctx = NULL,
    };
    ESP_ERROR_CHECK(esp_lcd_new_panel_io_spi((esp_lcd_spi_bus_handle_t)TFT_SPI_HOST, &io_config, &io_handle));

    esp_lcd_panel_dev_config_t panel_config = {
        .reset_gpio_num = TFT_RST_GPIO,
        .rgb_ele_order = LCD_RGB_ELEMENT_ORDER_RGB,
        .bits_per_pixel = 16,
    };
    ESP_ERROR_CHECK(esp_lcd_new_panel_st7789(io_handle, &panel_config, &s_panel));
    ESP_ERROR_CHECK(esp_lcd_panel_reset(s_panel));
    ESP_ERROR_CHECK(esp_lcd_panel_init(s_panel));
    esp_lcd_panel_set_gap(s_panel, TFT_OFFSET_X, TFT_OFFSET_Y);
    esp_lcd_panel_invert_color(s_panel, true);
    esp_lcd_panel_disp_on_off(s_panel, true);

    xSemaphoreTake(s_ui_lock, portMAX_DELAY);
    redraw_locked();
    xSemaphoreGive(s_ui_lock);
    ESP_LOGI(TAG, "TFT SPI UI initialized (%dx%d)", TFT_WIDTH, TFT_HEIGHT);
}

void tft_ui_set_power(bool on) {
    if (TFT_BLK_GPIO != GPIO_NUM_NC) {
        gpio_set_level(TFT_BLK_GPIO, on ? 1 : 0);
    }
    if (s_panel) {
        esp_lcd_panel_disp_on_off(s_panel, on);
    }
}

void tft_ui_set_status(const char *wifi_text, const char *ws_text, int volume_pct, bool muted) {
    if (!s_ui_lock) return;
    xSemaphoreTake(s_ui_lock, portMAX_DELAY);
    if (wifi_text) snprintf(s_wifi, sizeof(s_wifi), "%s", wifi_text);
    if (ws_text) snprintf(s_ws, sizeof(s_ws), "%s", ws_text);
    if (volume_pct >= 0) s_vol = volume_pct;
    s_muted = muted;
    redraw_locked();
    xSemaphoreGive(s_ui_lock);
}

void tft_ui_set_qr(const char *text) {
    if (!s_ui_lock) return;
    xSemaphoreTake(s_ui_lock, portMAX_DELAY);
    if (text && text[0] != '\0') {
        snprintf(s_qr_text, sizeof(s_qr_text), "%s", text);
    } else {
        s_qr_text[0] = '\0';
    }
    s_qr_drawn = false;
    redraw_locked();
    xSemaphoreGive(s_ui_lock);
}

static void utf8_vi_to_ascii(const char *src, char *dst, size_t max_len) {
    size_t i = 0;
    const unsigned char *s = (const unsigned char *)src;
    while (*s && i + 1 < max_len) {
        if (s[0] < 0x80) {
            dst[i++] = (char)s[0];
            s++;
        } else if (s[0] == 0xC3 && s[1]) {
            unsigned char c = s[1];
            char rep = '?';
            if ((c >= 0xA0 && c <= 0xA5)) rep = 'a';
            else if ((c >= 0x80 && c <= 0x85)) rep = 'A';
            else if ((c >= 0xA8 && c <= 0xAB)) rep = 'e';
            else if ((c >= 0x88 && c <= 0x8B)) rep = 'E';
            else if ((c >= 0xAC && c <= 0xAF)) rep = 'i';
            else if ((c >= 0x8C && c <= 0x8F)) rep = 'I';
            else if ((c >= 0xB2 && c <= 0xB6) || c == 0xB8) rep = 'o';
            else if ((c >= 0x92 && c <= 0x96)) rep = 'O';
            else if ((c >= 0xB9 && c <= 0xBC)) rep = 'u';
            else if ((c >= 0x99 && c <= 0x9C)) rep = 'U';
            else if (c == 0xBD) rep = 'y';
            else if (c == 0x9D) rep = 'Y';
            dst[i++] = rep;
            s += 2;
        } else if (s[0] == 0xC4 && (s[1] == 0x90 || s[1] == 0x91)) {
            dst[i++] = (s[1] == 0x90) ? 'D' : 'd';
            s += 2;
        } else if (s[0] == 0xC4 && (s[1] == 0xA8 || s[1] == 0xA9)) {
            dst[i++] = (s[1] == 0xA8) ? 'I' : 'i';
            s += 2;
        } else if (s[0] == 0xC5 && (s[1] == 0xA8 || s[1] == 0xA9)) {
            dst[i++] = (s[1] == 0xA8) ? 'U' : 'u';
            s += 2;
        } else if (s[0] == 0xC6 && (s[1] == 0xA0 || s[1] == 0xA1)) {
            dst[i++] = (s[1] == 0xA0) ? 'O' : 'o';
            s += 2;
        } else if (s[0] == 0xC6 && (s[1] == 0xAF || s[1] == 0xB0)) {
            dst[i++] = (s[1] == 0xAF) ? 'U' : 'u';
            s += 2;
        } else if (s[0] == 0xE1 && s[1] == 0xBA && s[2]) {
            unsigned char c = s[2];
            char rep = '?';
            if (c >= 0xA0 && c <= 0xB7) rep = (c % 2 == 0) ? 'A' : 'a';
            else if (c >= 0xB8 && c <= 0xBF) rep = (c % 2 == 0) ? 'E' : 'e';
            dst[i++] = rep;
            s += 3;
        } else if (s[0] == 0xE1 && s[1] == 0xBB && s[2]) {
            unsigned char c = s[2];
            char rep = '?';
            if (c >= 0x80 && c <= 0x87) rep = (c % 2 == 0) ? 'E' : 'e';
            else if (c >= 0x88 && c <= 0x8B) rep = (c % 2 == 0) ? 'I' : 'i';
            else if (c >= 0x8C && c <= 0xA3) rep = (c % 2 == 0) ? 'O' : 'o';
            else if (c >= 0xA4 && c <= 0xB1) rep = (c % 2 == 0) ? 'U' : 'u';
            else if (c >= 0xB2 && c <= 0xB9) rep = (c % 2 == 0) ? 'Y' : 'y';
            dst[i++] = rep;
            s += 3;
        } else {
            // Skip other multi-byte UTF-8 sequence
            if ((s[0] & 0xE0) == 0xC0 && s[1]) s += 2;
            else if ((s[0] & 0xF0) == 0xE0 && s[1] && s[2]) s += 3;
            else if ((s[0] & 0xF8) == 0xF0 && s[1] && s[2] && s[3]) s += 4;
            else s++;
        }
    }
    dst[i] = '\0';
}

static void push_log_line_locked(const char *line, size_t len) {
    if (s_log_count >= MAX_LOG_LINES) {
        memmove(s_logs[0], s_logs[1], (MAX_LOG_LINES - 1) * (MAX_LINE_LEN + 1));
        s_log_count = MAX_LOG_LINES - 1;
    }
    if (len > MAX_LINE_LEN) len = MAX_LINE_LEN;
    memcpy(s_logs[s_log_count], line, len);
    s_logs[s_log_count][len] = '\0';
    s_log_count++;
}

void tft_ui_log(const char *fmt, ...) {
    char raw[128];
    char ascii[128];
    va_list args;
    va_start(args, fmt);
    vsnprintf(raw, sizeof(raw), fmt, args);
    va_end(args);

    ESP_LOGI("UI_LOG", "%s", raw);
    if (!s_ui_lock) return;

    utf8_vi_to_ascii(raw, ascii, sizeof(ascii));
    xSemaphoreTake(s_ui_lock, portMAX_DELAY);

    const char *p = ascii;
    if (*p == '\0') {
        push_log_line_locked("", 0);
    }
    while (*p) {
        size_t rem = strlen(p);
        if (rem <= MAX_LINE_LEN) {
            push_log_line_locked(p, rem);
            break;
        }
        size_t split = MAX_LINE_LEN;
        while (split > 0 && p[split] != ' ') {
            split--;
        }
        if (split == 0) split = MAX_LINE_LEN;
        push_log_line_locked(p, split);
        p += split;
        while (*p == ' ') p++;
    }

    redraw_locked();
    xSemaphoreGive(s_ui_lock);
}
