#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum {
    TONE_STARTUP = 0,
    TONE_WIFI_AP_WAIT,
    TONE_WIFI_CONNECTED,
    TONE_VOL_BEEP,
    TONE_MUTE_BEEP,
} system_tone_t;

void audio_player_init(void);
void audio_player_play_opus_frame(const uint8_t *opus_data, size_t len);
void audio_player_play_embedded_opus(const uint8_t *start, const uint8_t *end);
void audio_player_play_tone(system_tone_t tone);

int  audio_player_get_volume(void);
int  audio_player_change_volume(int delta);
bool audio_player_is_muted(void);
bool audio_player_toggle_mute(void);
