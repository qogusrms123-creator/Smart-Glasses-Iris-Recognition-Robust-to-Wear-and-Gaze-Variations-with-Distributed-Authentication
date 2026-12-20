// Shared helpers of the hardened lab builds (iris_hardened_lab.cpp), reused by
// the TLS RAM lab (iris_tls_lab.cpp) so both run the same capture, inference,
// cleanup and residue code.
#pragma once
#include <cstddef>
#include <cstdint>
#include "esp_camera.h"
#include "iris_camera.h"
#include "iris_security_esp.h"
#include "pipeline_ram_probe.h"

esp_err_t iris_hardened_radio_start(bool *entropy_active);
camera_fb_t *iris_camera_take_fresh();
void iris_camera_park(camera_fb_t *frame);
const uint8_t *iris_camera_parked(size_t *bytes);
size_t iris_camera_dma_scrubbed();

namespace iris_lab {
constexpr uint64_t REQUEST_LIFETIME_MS = 15000;   // same as the product (iris_product_main.cpp)
constexpr uint64_t FRAME_MAX_AGE_MS = 2000;

extern iris_esp_keys keys;
extern bool entropy_active;
extern iris_attempt_limiter limiter;

struct Lab {
    IrisModel &model;
    const IrisBuffers &buffers;
    const uint8_t *fixture;
    size_t fixture_bytes;
    bool live_camera = false;
    camera_fb_t *frame = nullptr;
    bool fresh_frame = false;
    size_t camera_jpeg_bytes = 0;
    int64_t resume_us = 0;
    bool released = false;
    int extract_code = 0;
    IrisStageTimes times{};
    iris_ram_probe probe{};
    void *user = nullptr;      // extension data of a specific lab (e.g. the TLS transport)
};

struct Pools { size_t internal, psram; };
Pools pools();

uint64_t now_ms(void *);
int key_read(void *, uint32_t version, uint8_t *out);
int hw_random(void *, uint8_t *out, size_t bytes);
int capture(void *context, iris_frame_status *frame);
int infer(void *context, const float **embedding, size_t *count);
void release(void *context);
void mark(void *context, iris_sec_phase phase);
size_t nonzero(const void *data, size_t bytes);
size_t residue(const Lab &lab, size_t &checked);
size_t scrub_stack();
void print_stages(const Lab &lab, const char *group);
// Open iris_secrets with the TEST-ONLY embedded XTS key and check key version 1.
bool open_keys(Pools &before, Pools &after, bool &key_present);
}
