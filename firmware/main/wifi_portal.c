#include "wifi_portal.h"
#include "audio_player.h"
#include "board_config.h"
#include "tft_ui.h"

#include <esp_event.h>
#include <esp_http_server.h>
#include <esp_log.h>
#include <esp_mac.h>
#include <esp_netif.h>
#include <esp_wifi.h>
#include <freertos/FreeRTOS.h>
#include <freertos/event_groups.h>
#include <lwip/sockets.h>
#include <lwip/inet.h>
#include <nvs.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const char *TAG = "wifi_portal";

#define WIFI_CONNECTED_BIT BIT0
#define MAX_RETRY 6

static EventGroupHandle_t s_wifi_ev = NULL;
static httpd_handle_t s_httpd = NULL;
static esp_netif_t *s_sta_netif = NULL;
static esp_netif_t *s_ap_netif = NULL;

static bool s_connected = false;
static bool s_ap_mode = false;
static int s_retry_count = 0;
static char s_ssid[33] = {0};
static char s_pass[65] = {0};
static char s_ip_str[20] = "0.0.0.0";

extern const uint8_t wifi_ap_mode_opus_stream_start[] asm("_binary_wifi_ap_mode_opus_stream_start");
extern const uint8_t wifi_ap_mode_opus_stream_end[]   asm("_binary_wifi_ap_mode_opus_stream_end");

static void start_ap_mode(void);

static bool load_wifi_creds(char *ssid, size_t s_len, char *pass, size_t p_len) {
    nvs_handle_t h;
    esp_err_t err = nvs_open("wifi_cfg", NVS_READONLY, &h);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "nvs_open wifi_cfg failed: %s", esp_err_to_name(err));
        return false;
    }
    err = nvs_get_str(h, "ssid", ssid, &s_len);
    bool ok = (err == ESP_OK && strlen(ssid) > 0);
    if (!ok) {
        ESP_LOGW(TAG, "nvs_get_str ssid failed: %s", esp_err_to_name(err));
    }
    if (nvs_get_str(h, "pass", pass, &p_len) != ESP_OK) pass[0] = '\0';
    nvs_close(h);
    return ok;
}

static void save_wifi_creds(const char *ssid, const char *pass) {
    nvs_handle_t h;
    if (nvs_open("wifi_cfg", NVS_READWRITE, &h) == ESP_OK) {
        nvs_set_str(h, "ssid", ssid);
        nvs_set_str(h, "pass", pass);
        nvs_commit(h);
        nvs_close(h);
    }
}

static void url_decode(char *dst, const char *src, size_t max_len) {
    size_t i = 0;
    while (*src && i + 1 < max_len) {
        if (*src == '+') {
            dst[i++] = ' ';
            src++;
        } else if (*src == '%' && src[1] && src[2]) {
            char hex[3] = {src[1], src[2], 0};
            dst[i++] = (char)strtol(hex, NULL, 16);
            src += 3;
        } else {
            dst[i++] = *src++;
        }
    }
    dst[i] = '\0';
}

static esp_err_t http_index_handler(httpd_req_t *req) {
    // Scan nearby WiFi APs
    uint16_t ap_num = 12;
    wifi_ap_record_t aps[12];
    esp_wifi_scan_start(NULL, true);
    esp_wifi_scan_get_ap_records(&ap_num, aps);

    char *html = malloc(4096);
    if (!html) return ESP_ERR_NO_MEM;

    int pos = snprintf(html, 4096,
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>SmartSpeaker WiFi</title>"
        "<style>body{font-family:sans-serif;max-width:420px;margin:24px auto;padding:0 16px;background:#0f172a;color:#f8fafc}"
        "input,select,button{width:100%%;padding:12px;margin:8px 0;border-radius:8px;border:1px solid #334155;box-sizing:border-box;font-size:15px}"
        "input,select{background:#1e293b;color:#fff}button{background:#0ea5e9;color:#fff;font-weight:700;border:none}</style></head>"
        "<body><h2>SmartSpeaker WiFi Setup</h2>"
        "<form method='POST' action='/save'>"
        "<label>Chon mang WiFi:</label><select name='ssid'>");

    for (int i = 0; i < ap_num && pos < 3200; i++) {
        if (aps[i].ssid[0] == '\0') continue;
        pos += snprintf(html + pos, 4096 - pos, "<option value='%s'>%s (%d dBm)</option>",
                        (char *)aps[i].ssid, (char *)aps[i].ssid, aps[i].rssi);
    }

    snprintf(html + pos, 4096 - pos,
        "</select><label>Hoac nhap ten WiFi:</label><input name='custom_ssid' placeholder='Bo trong neu da chon o tren'>"
        "<label>Mat khau WiFi:</label><input type='password' name='pass' placeholder='Mat khau'>"
        "<button type='submit'>Ket noi ngay</button></form></body></html>");

    httpd_resp_set_type(req, "text/html");
    httpd_resp_send(req, html, HTTPD_RESP_USE_STRLEN);
    free(html);
    return ESP_OK;
}

static esp_err_t http_save_handler(httpd_req_t *req) {
    char buf[256] = {0};
    int len = httpd_req_recv(req, buf, sizeof(buf) - 1);
    if (len <= 0) return ESP_FAIL;
    buf[len] = '\0';

    char raw_ssid[64] = {0}, raw_custom[64] = {0}, raw_pass[96] = {0};
    char dec_ssid[33] = {0}, dec_custom[33] = {0}, dec_pass[65] = {0};

    httpd_query_key_value(buf, "ssid", raw_ssid, sizeof(raw_ssid));
    httpd_query_key_value(buf, "custom_ssid", raw_custom, sizeof(raw_custom));
    httpd_query_key_value(buf, "pass", raw_pass, sizeof(raw_pass));

    url_decode(dec_ssid, raw_ssid, sizeof(dec_ssid));
    url_decode(dec_custom, raw_custom, sizeof(dec_custom));
    url_decode(dec_pass, raw_pass, sizeof(dec_pass));

    const char *final_ssid = strlen(dec_custom) > 0 ? dec_custom : dec_ssid;
    if (strlen(final_ssid) == 0) {
        httpd_resp_sendstr(req, "SSID khong hop le!");
        return ESP_OK;
    }

    save_wifi_creds(final_ssid, dec_pass);
    httpd_resp_sendstr(req, "<html><body style='font-family:sans-serif;text-align:center;padding:40px'>"
                            "<h2>Da luu WiFi! Dang khoi dong lai de ket noi...</h2></body></html>");

    tft_ui_log("Saved WiFi: %s", final_ssid);
    vTaskDelay(pdMS_TO_TICKS(1000));
    esp_restart();
    return ESP_OK;
}

static esp_err_t http_404_redirect(httpd_req_t *req, httpd_err_code_t err) {
    httpd_resp_set_status(req, "302 Found");
    httpd_resp_set_hdr(req, "Location", "http://192.168.4.1/");
    httpd_resp_send(req, NULL, 0);
    return ESP_OK;
}

static void dns_server_task(void *arg) {
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock < 0) {
        vTaskDelete(NULL);
        return;
    }

    struct sockaddr_in bind_addr = {
        .sin_family = AF_INET,
        .sin_port = htons(53),
        .sin_addr.s_addr = htonl(INADDR_ANY),
    };
    if (bind(sock, (struct sockaddr *)&bind_addr, sizeof(bind_addr)) < 0) {
        close(sock);
        vTaskDelete(NULL);
        return;
    }

    uint8_t rx[512];
    uint8_t tx[512];
    struct sockaddr_in client_addr;
    socklen_t addr_len = sizeof(client_addr);

    while (s_ap_mode) {
        int len = recvfrom(sock, rx, sizeof(rx), 0, (struct sockaddr *)&client_addr, &addr_len);
        if (len < 12) continue;

        memcpy(tx, rx, len);
        tx[2] = 0x81; // Response, Recursion Desired
        tx[3] = 0x80; // Recursion Available, No error
        tx[6] = 0x00;
        tx[7] = 0x01; // 1 Answer RR

        // Append DNS Answer pointing to 192.168.4.1 (0xC0 0x0C name pointer)
        if (len + 16 <= (int)sizeof(tx)) {
            int p = len;
            tx[p++] = 0xC0; tx[p++] = 0x0C; // Name pointer to question
            tx[p++] = 0x00; tx[p++] = 0x01; // Type A
            tx[p++] = 0x00; tx[p++] = 0x01; // Class IN
            tx[p++] = 0x00; tx[p++] = 0x00; tx[p++] = 0x00; tx[p++] = 0x3C; // TTL 60s
            tx[p++] = 0x00; tx[p++] = 0x04; // RDLENGTH 4
            tx[p++] = 192;  tx[p++] = 168;  tx[p++] = 4;    tx[p++] = 1;    // 192.168.4.1
            sendto(sock, tx, p, 0, (struct sockaddr *)&client_addr, addr_len);
        }
    }

    close(sock);
    vTaskDelete(NULL);
}

static void start_ap_mode(void) {
    if (s_ap_mode) return;
    s_ap_mode = true;
    s_connected = false;

    const char *ap_ssid = SMARTSPEAKER_AP_PREFIX;

    wifi_config_t ap_cfg = {
        .ap = {
            .max_connection = 4,
            .authmode = WIFI_AUTH_OPEN,
            .channel = 1,
        },
    };
    snprintf((char *)ap_cfg.ap.ssid, sizeof(ap_cfg.ap.ssid), "%s", ap_ssid);
    ap_cfg.ap.ssid_len = strlen(ap_ssid);

    esp_wifi_stop();
    esp_wifi_set_mode(WIFI_MODE_APSTA);
    esp_wifi_set_config(WIFI_IF_AP, &ap_cfg);
    esp_wifi_start();

    xTaskCreate(dns_server_task, "dns_captive", 3072, NULL, 4, NULL);

    if (!s_httpd) {
        httpd_config_t cfg = HTTPD_DEFAULT_CONFIG();
        cfg.max_uri_handlers = 8;
        cfg.lru_purge_enable = true;
        if (httpd_start(&s_httpd, &cfg) == ESP_OK) {
            httpd_uri_t idx = { .uri = "/", .method = HTTP_GET, .handler = http_index_handler };
            httpd_uri_t sav = { .uri = "/save", .method = HTTP_POST, .handler = http_save_handler };
            httpd_uri_t cap1 = { .uri = "/generate_204", .method = HTTP_GET, .handler = http_index_handler };
            httpd_uri_t cap2 = { .uri = "/hotspot-detect.html", .method = HTTP_GET, .handler = http_index_handler };
            httpd_uri_t cap3 = { .uri = "/connecttest.txt", .method = HTTP_GET, .handler = http_index_handler };
            httpd_register_uri_handler(s_httpd, &idx);
            httpd_register_uri_handler(s_httpd, &sav);
            httpd_register_uri_handler(s_httpd, &cap1);
            httpd_register_uri_handler(s_httpd, &cap2);
            httpd_register_uri_handler(s_httpd, &cap3);
            httpd_register_err_handler(s_httpd, HTTPD_404_NOT_FOUND, http_404_redirect);
        }
    }

    char status[40];
    snprintf(status, sizeof(status), "AP: %s", ap_ssid);
    tft_ui_set_qr(NULL);
    tft_ui_set_status(status, "Setup: 192.168.4.1", audio_player_get_volume(), audio_player_is_muted());
    tft_ui_log("AP Mode: %s", ap_ssid);
    tft_ui_log("Open http://192.168.4.1");
    audio_player_play_tone(TONE_WIFI_AP_WAIT);
    audio_player_play_embedded_opus(wifi_ap_mode_opus_stream_start, wifi_ap_mode_opus_stream_end);
}

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data) {
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        if (!s_ap_mode) esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        s_connected = false;
        if (s_ap_mode) return;
        if (s_retry_count < MAX_RETRY) {
            s_retry_count++;
            tft_ui_log("Retry WiFi (%d/%d)...", s_retry_count, MAX_RETRY);
            esp_wifi_connect();
        } else {
            tft_ui_log("WiFi Fail -> AP Mode");
            start_ap_mode();
        }
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *ev = (ip_event_got_ip_t *)data;
        snprintf(s_ip_str, sizeof(s_ip_str), IPSTR, IP2STR(&ev->ip_info.ip));
        s_connected = true;
        s_retry_count = 0;

        char wifi_hdr[64];
        snprintf(wifi_hdr, sizeof(wifi_hdr), "%.16s (%s)", s_ssid, s_ip_str);
        tft_ui_set_status(wifi_hdr, "WS: Connecting...", audio_player_get_volume(), audio_player_is_muted());
        tft_ui_log("WiFi OK: %s", s_ssid);
        tft_ui_log("IP: %s", s_ip_str);
        audio_player_play_tone(TONE_WIFI_CONNECTED);

        xEventGroupSetBits(s_wifi_ev, WIFI_CONNECTED_BIT);
    }
}

void wifi_portal_start(void) {
    s_wifi_ev = xEventGroupCreate();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    s_sta_netif = esp_netif_create_default_wifi_sta();
    s_ap_netif = esp_netif_create_default_wifi_ap();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    ESP_ERROR_CHECK(esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, NULL));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event_handler, NULL, NULL));

    if (load_wifi_creds(s_ssid, sizeof(s_ssid), s_pass, sizeof(s_pass))) {
        tft_ui_log("Connecting WiFi: %s", s_ssid);
        wifi_config_t sta_cfg = {0};
        strncpy((char *)sta_cfg.sta.ssid, s_ssid, sizeof(sta_cfg.sta.ssid) - 1);
        strncpy((char *)sta_cfg.sta.password, s_pass, sizeof(sta_cfg.sta.password) - 1);
        ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
        ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &sta_cfg));
        ESP_ERROR_CHECK(esp_wifi_start());
    } else {
        tft_ui_log("No WiFi saved -> AP");
        start_ap_mode();
    }
}

void wifi_portal_reset_and_enter_ap(void) {
    nvs_handle_t h;
    if (nvs_open("wifi_cfg", NVS_READWRITE, &h) == ESP_OK) {
        nvs_erase_all(h);
        nvs_commit(h);
        nvs_close(h);
    }
    s_ap_mode = false;
    tft_ui_log("Reset WiFi -> AP Mode");
    start_ap_mode();
}

bool wifi_portal_is_connected(void) { return s_connected; }
void wifi_portal_get_ssid(char *out, size_t max_len) { snprintf(out, max_len, "%s", s_ssid); }
void wifi_portal_get_ip(char *out, size_t max_len) { snprintf(out, max_len, "%s", s_ip_str); }
