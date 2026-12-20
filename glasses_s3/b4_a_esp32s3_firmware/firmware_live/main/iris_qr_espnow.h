// ESP-NOW receiver for the ESP32-CAM QR trigger (rehearsal build). Frame and keys: iris_security/qr_link.
#pragma once
#include "esp_err.h"
#include "iris_qr_frame.h"
#include "iris_security_esp.h"

#ifdef __cplusplus
extern "C" {
#endif

// After the Wi-Fi station started. Reads qr_link (32 B) and qr_peer (camera MAC) from iris_secrets and the
// last counter from iris_state. ESP_ERR_NOT_FOUND: the kit has no link (the trigger then takes USB only).
esp_err_t iris_qr_espnow_start(const iris_esp_keys *keys);
// Drops frames that arrived while a request ran.
void iris_qr_espnow_flush(void);
// Non-blocking. 1 with *kind set (IQR_VERIFY or IQR_ENROLL) for one authentic, fresh frame; 0 otherwise.
// The counter is stored before 1 is returned (fail closed on a storage error).
int iris_qr_espnow_poll(enum iqr_kind *kind);

#ifdef __cplusplus
}
#endif
