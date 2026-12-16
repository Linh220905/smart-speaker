#include "audio_player.h"
#include "board_config.h"

#include <driver/i2s_std.h>
#include <esp_audio_dec.h>
#include <esp_audio_dec_default.h>
#include <esp_log.h>
#include <freertos/FreeRTOS.h>
#include <math.h>
#include <nvs.h>
#include <stdlib.h>
#include <string.h>

static const char *TAG = "audio_player";

#define PCM_FRAME_SAMPLES 1440  // 24kHz * 60ms
#define PCM_FRAME_BYTES   (PCM_FRAME_SAMPLES * 2)

static i2s_chan_handle_t s_tx_chan = NULL;
static esp_audio_dec_handle_t s_opus_dec = NULL;
static int16_t s_pcm_buf[PCM_FRAME_SAMPLES];
static int s_volume_pct = 90;
static bool s_muted = false;

static void save_volume_nvs(int vol) {
    nvs_handle_t h;
    if (nvs_open("speaker", NVS_READWRITE, &h) == ESP_OK) {
        nvs_set_i32(h, "volume", vol);
        nvs_commit(h);
        nvs_close(h);
    }
}

static void write_pcm_with_volume(const int16_t *samples, size_t count) {
    if (!s_tx_chan || s_muted || s_volume_pct <= 0) return;

    // Duplicate mono sample to Stereo (L=sample, R=sample) so all MAX98357A boards play clearly
    int16_t stereo[256];
    float gain = ((float)s_volume_pct / 100.0f) * 1.25f;

    size_t offset = 0;
    while (offset < count) {
        size_t chunk = count - offset;
        if (chunk > 128) chunk = 128;
        for (size_t i = 0; i < chunk; i++) {
            int32_t v = (int32_t)((float)samples[offset + i] * gain);
            if (v > 32767) v = 32767;
            if (v < -32768) v = -32768;
            stereo[i * 2]     = (int16_t)v;
            stereo[i * 2 + 1] = (int16_t)v;
        }
        size_t bytes_written = 0;
        i2s_channel_write(s_tx_chan, stereo, chunk * 2 * sizeof(int16_t), &bytes_written, pdMS_TO_TICKS(500));
        offset += chunk;
    }
}

static void play_sine_note(float freq_hz, int duration_ms, float amp) {
    if (!s_tx_chan) return;
    int total_samples = (AUDIO_SAMPLE_RATE * duration_ms) / 1000;
    int16_t buf[256];
    int attack = AUDIO_SAMPLE_RATE / 120;
    int release = AUDIO_SAMPLE_RATE / 100;  // 10ms fade-out de khong bi "tach" cuoi not
    if (release > total_samples / 2) release = total_samples / 2;
    int idx = 0;

    while (idx < total_samples) {
        int chunk = total_samples - idx;
        if (chunk > 256) chunk = 256;
        for (int i = 0; i < chunk; i++) {
            int n = idx + i;
            float t = (float)n / (float)AUDIO_SAMPLE_RATE;
            float env = (n < attack) ? ((float)n / (float)attack) : expf(-5.5f * t);
            int remain = total_samples - n;
            if (release > 0 && remain < release) env *= (float)remain / (float)release;
            float val = sinf(2.0f * (float)M_PI * freq_hz * t) * amp * env;
            buf[i] = (int16_t)(val * 32767.0f);
        }
        write_pcm_with_volume(buf, chunk);
        idx += chunk;
    }
}

void audio_player_init(void) {
    // Load saved volume
    nvs_handle_t h;
    if (nvs_open("speaker", NVS_READONLY, &h) == ESP_OK) {
        int32_t saved = 80;
        if (nvs_get_i32(h, "volume", &saved) == ESP_OK && saved >= 0 && saved <= 100) {
            s_volume_pct = (int)saved;
        }
        nvs_close(h);
    }

    // Configure I2S TX for MAX98357A (24kHz mono 16-bit)
    i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    chan_cfg.dma_desc_num = 6;
    chan_cfg.dma_frame_num = 480;
    // Khi het du lieu, DMA tu phat 0 (im lang) thay vi lap lai buffer cu -> het re sau tieng beep
    chan_cfg.auto_clear_after_cb = true;
    ESP_ERROR_CHECK(i2s_new_channel(&chan_cfg, &s_tx_chan, NULL));

    i2s_std_config_t std_cfg = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(AUDIO_SAMPLE_RATE),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO),
        .gpio_cfg = {
            .mclk = I2S_GPIO_UNUSED,
            .bclk = I2S_BCLK_GPIO,
            .ws = I2S_LRC_GPIO,
            .dout = I2S_DOUT_GPIO,
            .din = I2S_GPIO_UNUSED,
            .invert_flags = { .mclk_inv = false, .bclk_inv = false, .ws_inv = false },
        },
    };
    ESP_ERROR_CHECK(i2s_channel_init_std_mode(s_tx_chan, &std_cfg));
    ESP_ERROR_CHECK(i2s_channel_enable(s_tx_chan));

    // Register & open Opus decoder (24kHz mono, 60ms frames)
    ESP_ERROR_CHECK(esp_audio_dec_register_default());
    esp_opus_dec_cfg_t opus_cfg = {
        .sample_rate = AUDIO_SAMPLE_RATE,
        .channel = 1,
        .frame_duration = ESP_OPUS_DEC_FRAME_DURATION_60_MS,
        .self_delimited = false,
    };
    esp_audio_dec_cfg_t dec_cfg = {
        .type = ESP_AUDIO_TYPE_OPUS,
        .cfg = &opus_cfg,
        .cfg_sz = sizeof(opus_cfg),
    };
    ESP_ERROR_CHECK(esp_audio_dec_open(&dec_cfg, &s_opus_dec));
    ESP_LOGI(TAG, "MAX98357A I2S + Opus decoder ready (vol=%d%%)", s_volume_pct);
}

void audio_player_play_opus_frame(const uint8_t *opus_data, size_t len) {
    if (!s_opus_dec || !opus_data || len == 0) return;

    esp_audio_dec_in_raw_t raw = {
        .buffer = (uint8_t *)opus_data,
        .len = (uint32_t)len,
    };
    esp_audio_dec_out_frame_t out = {
        .buffer = (uint8_t *)s_pcm_buf,
        .len = PCM_FRAME_BYTES,
    };

    esp_audio_err_t ret = esp_audio_dec_process(s_opus_dec, &raw, &out);
    if (ret == ESP_AUDIO_ERR_OK && out.decoded_size > 0) {
        write_pcm_with_volume(s_pcm_buf, out.decoded_size / sizeof(int16_t));
    }
}

void audio_player_play_embedded_opus(const uint8_t *start, const uint8_t *end) {
    if (!start || !end || start >= end) return;
    const uint8_t *p = start;
    while (p + 2 <= end) {
        uint16_t pkt_len = (uint16_t)p[0] | ((uint16_t)p[1] << 8);
        p += 2;
        if (pkt_len == 0 || p + pkt_len > end) break;
        audio_player_play_opus_frame(p, pkt_len);
        p += pkt_len;
    }
}

static void play_silence_ms(int duration_ms) {
    if (!s_tx_chan || duration_ms <= 0) return;
    int total_samples = (AUDIO_SAMPLE_RATE * duration_ms) / 1000;
    int16_t zeros[256] = {0};
    int idx = 0;
    while (idx < total_samples) {
        int chunk = total_samples - idx;
        if (chunk > 128) chunk = 128;
        size_t bytes_written = 0;
        i2s_channel_write(s_tx_chan, zeros, chunk * 2 * sizeof(int16_t), &bytes_written, pdMS_TO_TICKS(500));
        idx += chunk;
    }
}

void audio_player_play_tone(system_tone_t tone) {
    switch (tone) {
        case TONE_STARTUP:
            // 3 distinct crisp beeps ("tit - tit - tit") to confirm speaker works
            for (int i = 0; i < 3; i++) {
                play_sine_note(1500.0f, 85, 0.30f);
                play_silence_ms(95);
            }
            play_silence_ms(180);
            break;
        case TONE_WIFI_AP_WAIT:
            play_sine_note(880.0f, 120, 0.22f);
            play_sine_note(660.0f, 150, 0.22f);
            break;
        case TONE_WIFI_CONNECTED:
            play_sine_note(783.99f, 110, 0.26f);
            play_sine_note(1046.50f, 200, 0.30f);
            break;
        case TONE_VOL_BEEP:
            play_sine_note(1200.0f, 60, 0.20f);
            break;
        case TONE_MUTE_BEEP:
            play_sine_note(440.0f, 110, 0.20f);
            break;
    }
}

int audio_player_get_volume(void) { return s_volume_pct; }

int audio_player_change_volume(int delta) {
    s_volume_pct += delta;
    if (s_volume_pct > 100) s_volume_pct = 100;
    if (s_volume_pct < 0) s_volume_pct = 0;
    s_muted = false;
    save_volume_nvs(s_volume_pct);
    audio_player_play_tone(TONE_VOL_BEEP);
    return s_volume_pct;
}

bool audio_player_is_muted(void) { return s_muted; }

bool audio_player_toggle_mute(void) {
    s_muted = !s_muted;
    if (!s_muted) audio_player_play_tone(TONE_VOL_BEEP);
    return s_muted;
}
