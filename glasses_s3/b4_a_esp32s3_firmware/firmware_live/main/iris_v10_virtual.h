// QEMU V10 image only (IRIS_V10): glasses -> Funnel mTLS -> 3-server MPC, from the board's own embedding.
#pragma once
#include "esp_http_server.h"
void iris_v10_virtual_note_embedding(const float *embedding);   // after a successful /infer
esp_err_t iris_v10_virtual_http(httpd_req_t *req);              // POST /v10/auth, POST /v10/enroll
