#pragma once

#include <stdbool.h>
#include <stddef.h>

void wifi_portal_start(void);
void wifi_portal_reset_and_enter_ap(void);
bool wifi_portal_is_connected(void);
void wifi_portal_get_ssid(char *out, size_t max_len);
void wifi_portal_get_ip(char *out, size_t max_len);
