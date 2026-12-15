#include "ws_client.h"
#include "audio_player.h"
#include "board_config.h"
#include "tft_ui.h"
#include "wifi_portal.h"

#include <cJSON.h>
#include <esp_log.h>
#include <esp_mac.h>
#include <esp_websocket_client.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <freertos/task.h>
#include <stdio.h>
#include <string.h>

static const char *TAG = "ws_client";

#define OPUS_QUEUE_LEN      32
#define OPUS_MAX_PACKET_SZ  512

typedef struct {
    uint16_t len;
    uint8_t data[OPUS_MAX_PACKET_SZ];
} opus_pkt_t;

static esp_websocket_client_handle_t s_ws = NULL;
static QueueHandle_t s_opus_queue = NULL;
static bool s_announced_wifi = false;

static void audio_playback_task(void *arg) {
    opus_pkt_t pkt;
    while (1) {
        if (xQueueReceive(s_opus_queue, &pkt, portMAX_DELAY) == pdTRUE) {
            audio_player_play_opus_frame(pkt.data, pkt.len);
        }
    }
}

static void send_hello(esp_websocket_client_handle_t client) {
    const char *hello =
        "{\"type\":\"hello\",\"version\":1,\"transport\":\"websocket\","
        "\"audio_params\":{\"format\":\"opus\",\"sample_rate\":24000,\"channels\":1,\"frame_duration\":60}}";
    esp_websocket_client_send_text(client, hello, strlen(hello), portMAX_DELAY);
}

static void send_announce_wifi(esp_websocket_client_handle_t client) {
    char ssid[33] = {0};
    wifi_portal_get_ssid(ssid, sizeof(ssid));
    if (strlen(ssid) == 0) return;

    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "type", "announce_wifi");
    cJSON_AddStringToObject(root, "ssid", ssid);
    char *json = cJSON_PrintUnformatted(root);
    if (json) {
        esp_websocket_client_send_text(client, json, strlen(json), portMAX_DELAY);
        cJSON_free(json);
    }
    cJSON_Delete(root);
}

static void handle_json_message(const char *data, int len) {
    cJSON *root = cJSON_ParseWithLength(data, len);
    if (!root) return;

    cJSON *type = cJSON_GetObjectItem(root, "type");
    if (!cJSON_IsString(type)) {
        cJSON_Delete(root);
        return;
    }

    if (strcmp(type->valuestring, "hello") == 0) {
        tft_ui_set_status(NULL, "WS: OK (Ready)", audio_player_get_volume(), audio_player_is_muted());
        tft_ui_log("WS Connected! Ready.");
        if (!s_announced_wifi) {
            s_announced_wifi = true;
            send_announce_wifi(s_ws);
        }
    } else if (strcmp(type->valuestring, "tts") == 0) {
        cJSON *state = cJSON_GetObjectItem(root, "state");
        cJSON *text = cJSON_GetObjectItem(root, "text");
        if (cJSON_IsString(state)) {
            if (strcmp(state->valuestring, "sentence_start") == 0 && cJSON_IsString(text)) {
                tft_ui_log("TTS: %s", text->valuestring);
            } else if (strcmp(state->valuestring, "start") == 0) {
                tft_ui_set_status(NULL, "WS: OK (Speaking)", audio_player_get_volume(), audio_player_is_muted());
            } else if (strcmp(state->valuestring, "stop") == 0) {
                tft_ui_set_status(NULL, "WS: OK (Ready)", audio_player_get_volume(), audio_player_is_muted());
            }
        }
    } else if (strcmp(type->valuestring, "ping") == 0) {
        const char *pong = "{\"type\":\"pong\"}";
        esp_websocket_client_send_text(s_ws, pong, strlen(pong), portMAX_DELAY);
    }

    cJSON_Delete(root);
}

static void ws_event_handler(void *arg, esp_event_base_t base, int32_t event_id, void *event_data) {
    esp_websocket_event_data_t *ev = (esp_websocket_event_data_t *)event_data;

    switch (event_id) {
        case WEBSOCKET_EVENT_CONNECTED:
            ESP_LOGI(TAG, "WebSocket connected -> sending hello");
            send_hello(s_ws);
            break;

        case WEBSOCKET_EVENT_DISCONNECTED:
            tft_ui_set_status(NULL, "WS: Reconnecting...", audio_player_get_volume(), audio_player_is_muted());
            tft_ui_log("WS Disconnected");
            break;

        case WEBSOCKET_EVENT_DATA:
            if (ev->op_code == 0x01 && ev->data_len > 0) {
                handle_json_message((const char *)ev->data_ptr, ev->data_len);
            } else if (ev->op_code == 0x02 && ev->data_len > 0 && ev->data_len <= OPUS_MAX_PACKET_SZ) {
                // Push binary Opus frame to dedicated playback queue (non-blocking WS thread)
                opus_pkt_t pkt;
                pkt.len = (uint16_t)ev->data_len;
                memcpy(pkt.data, ev->data_ptr, pkt.len);
                if (xQueueSend(s_opus_queue, &pkt, pdMS_TO_TICKS(100)) != pdTRUE) {
                    ESP_LOGW(TAG, "Opus queue full, dropping frame");
                }
            }
            break;

        case WEBSOCKET_EVENT_ERROR:
            tft_ui_log("ERR: WS error");
            break;

        default:
            break;
    }
}

static void ws_task(void *arg) {
    while (!wifi_portal_is_connected()) {
        vTaskDelay(pdMS_TO_TICKS(500));
    }

    uint8_t mac[6];
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    char headers[128];
    snprintf(headers, sizeof(headers),
             "device-id: %02X:%02X:%02X:%02X:%02X:%02X\r\n"
             "client-id: esp32c3\r\n"
             "protocol-version: 1\r\n",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);

    tft_ui_log("Connecting WS...");

    esp_websocket_client_config_t cfg = {
        .uri = SMARTSPEAKER_WS_URL,
        .headers = headers,
        .reconnect_timeout_ms = 3000,
        .network_timeout_ms = 10000,
        .buffer_size = 4096,
    };

    s_ws = esp_websocket_client_init(&cfg);
    esp_websocket_register_events(s_ws, WEBSOCKET_EVENT_ANY, ws_event_handler, NULL);
    esp_websocket_client_start(s_ws);

    vTaskDelete(NULL);
}

void ws_client_start(void) {
    s_opus_queue = xQueueCreate(OPUS_QUEUE_LEN, sizeof(opus_pkt_t));
    xTaskCreate(audio_playback_task, "audio_play", 20480, NULL, 6, NULL);
    xTaskCreate(ws_task, "ws_task", 6144, NULL, 5, NULL);
}
