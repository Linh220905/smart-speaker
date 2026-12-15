#pragma once

#include <driver/gpio.h>

// ── Server WebSocket URL (SmartSpeaker backend) ─────────────────────────
#define SMARTSPEAKER_WS_URL      "wss://spk.tanlinh.dev/"
#define SMARTSPEAKER_AP_PREFIX   "SmartSpeaker"
#define TEST_QR_CONTENT          "00020101021138540010A00000072701240006970422011007052202770208QRIBFTTA53037045802VN63048697"

// ── MAX98357A I2S Amplifier (24kHz mono 16-bit) ─────────────────────────
#define AUDIO_SAMPLE_RATE        24000
#define I2S_BCLK_GPIO            GPIO_NUM_4
#define I2S_LRC_GPIO             GPIO_NUM_5
#define I2S_DOUT_GPIO            GPIO_NUM_6

// ── TFT SPI Display (ST7789 240x240) ────────────────────────────────────
// Nếu màn hình của bạn là 240x320 hoặc 135x240, chỉ cần sửa WIDTH/HEIGHT/OFFSET
#define TFT_SPI_HOST             SPI2_HOST
#define TFT_SCK_GPIO             GPIO_NUM_2
#define TFT_MOSI_GPIO            GPIO_NUM_3
#define TFT_CS_GPIO              GPIO_NUM_7
#define TFT_DC_GPIO              GPIO_NUM_21
#define TFT_RST_GPIO             GPIO_NUM_10
#define TFT_BLK_GPIO             GPIO_NUM_1

#define TFT_WIDTH                240
#define TFT_HEIGHT               240
#define TFT_OFFSET_X             0
#define TFT_OFFSET_Y             0

// ── 3 Hardware Buttons (Active LOW, internal pull-up) ───────────────────
#define BTN_POWER_GPIO           GPIO_NUM_9   // Nhấn ngắn: Bật/Tắt loa | Nhấn giữ 3s: Cấu hình WiFi AP
#define BTN_VOL_UP_GPIO          GPIO_NUM_0   // Tăng âm lượng (+10%)
#define BTN_VOL_DOWN_GPIO        GPIO_NUM_20  // Giảm âm lượng (-10%)
