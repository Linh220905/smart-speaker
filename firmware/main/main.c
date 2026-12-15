#include "audio_player.h"
#include "board_config.h"
#include "tft_ui.h"
#include "wifi_portal.h"
#include "ws_client.h"

#include <driver/gpio.h>
#include <esp_log.h>
#include <esp_rom_sys.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <iot_button.h>
#include <button_gpio.h>
#include <nvs_flash.h>

static const char *TAG = "main";
static bool s_screen_on = true;

extern const uint8_t startup_wait_opus_stream_start[] asm("_binary_startup_wait_opus_stream_start");
extern const uint8_t startup_wait_opus_stream_end[]   asm("_binary_startup_wait_opus_stream_end");

static void on_vol_up_cb(void *arg, void *usr_data) {
    int vol = audio_player_change_volume(+10);
    tft_ui_set_status(NULL, NULL, vol, audio_player_is_muted());
    tft_ui_log("Volume: %d%%", vol);
}

static void on_vol_down_cb(void *arg, void *usr_data) {
    int vol = audio_player_change_volume(-10);
    tft_ui_set_status(NULL, NULL, vol, audio_player_is_muted());
    tft_ui_log("Volume: %d%%", vol);
}

static void on_power_click_cb(void *arg, void *usr_data) {
    bool muted = audio_player_toggle_mute();
    s_screen_on = !muted;
    tft_ui_set_power(s_screen_on);
    tft_ui_set_status(NULL, NULL, audio_player_get_volume(), muted);
    tft_ui_log(muted ? "Speaker MUTED" : "Speaker ON");
}

static void on_power_long_press_cb(void *arg, void *usr_data) {
    tft_ui_set_power(true);
    wifi_portal_reset_and_enter_ap();
}

static void init_buttons(void) {
    const button_config_t btn_cfg = {0};

    button_gpio_config_t up_gpio = { .gpio_num = BTN_VOL_UP_GPIO, .active_level = 0 };
    button_handle_t up_btn = NULL;
    if (iot_button_new_gpio_device(&btn_cfg, &up_gpio, &up_btn) == ESP_OK) {
        iot_button_register_cb(up_btn, BUTTON_SINGLE_CLICK, NULL, on_vol_up_cb, NULL);
    }

    button_gpio_config_t dn_gpio = { .gpio_num = BTN_VOL_DOWN_GPIO, .active_level = 0 };
    button_handle_t dn_btn = NULL;
    if (iot_button_new_gpio_device(&btn_cfg, &dn_gpio, &dn_btn) == ESP_OK) {
        iot_button_register_cb(dn_btn, BUTTON_SINGLE_CLICK, NULL, on_vol_down_cb, NULL);
    }

    button_gpio_config_t pwr_gpio = { .gpio_num = BTN_POWER_GPIO, .active_level = 0 };
    button_handle_t pwr_btn = NULL;
    if (iot_button_new_gpio_device(&btn_cfg, &pwr_gpio, &pwr_btn) == ESP_OK) {
        iot_button_register_cb(pwr_btn, BUTTON_SINGLE_CLICK, NULL, on_power_click_cb, NULL);
        iot_button_register_cb(pwr_btn, BUTTON_LONG_PRESS_START, NULL, on_power_long_press_cb, NULL);
    }
}

static void smartled_off(void) {
    gpio_config_t cfg = {
        .pin_bit_mask = (1ULL << GPIO_NUM_8),
        .mode = GPIO_MODE_OUTPUT,
    };
    gpio_config(&cfg);
    gpio_set_level(GPIO_NUM_8, 0);
    esp_rom_delay_us(80);
    for (int i = 0; i < 24; i++) {
        gpio_set_level(GPIO_NUM_8, 1);
        gpio_set_level(GPIO_NUM_8, 0);
        esp_rom_delay_us(1);
    }
    gpio_set_level(GPIO_NUM_8, 0);
    esp_rom_delay_us(80);
}

void app_main(void) {
    smartled_off();
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ESP_ERROR_CHECK(nvs_flash_init());
    }

    tft_ui_init();
    audio_player_init();
    init_buttons();

    tft_ui_set_status("WiFi: Waiting...", "WS: Offline", audio_player_get_volume(), false);
    tft_ui_set_qr(TEST_QR_CONTENT);
    tft_ui_log("SmartSpeaker C3 Booting...");
    audio_player_play_tone(TONE_STARTUP);
    audio_player_play_embedded_opus(startup_wait_opus_stream_start, startup_wait_opus_stream_end);

    wifi_portal_start();
    ws_client_start();

    ESP_LOGI(TAG, "SmartSpeaker ESP32-C3 started");
}
