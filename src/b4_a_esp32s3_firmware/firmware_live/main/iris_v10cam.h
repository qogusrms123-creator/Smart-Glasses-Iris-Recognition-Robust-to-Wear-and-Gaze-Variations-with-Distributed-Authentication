#pragma once
// V10 camera pipeline (team firmware iris_v10_camera_test, 2026-12-20) inside the product image:
// ESP-DL INT8 pupil crop (S1) -> S2 Lite segmentation -> 64x512 sheet -> C2 INT8 -> L2-normalized 128-D.
// Up to three frames per request; their vectors are averaged and normalized again (enroll needs 3 of 3,
// verify at least 1). The result goes to the unchanged V10 path (HD3 rotation, Q10, shares, MPC).
#include <cstddef>
#include <cstdint>

constexpr int IRIS_V10CAM_DIM = 128;

struct IrisV10camStats {
    int frames = 0, ok = 0;              // frames looked at, frames that gave a vector
    int status[3] = {-1, -1, -1};        // v6 status per frame (0 = OK), -1 = no frame
    long long decode_ms = 0, s1_ms = 0, s2_ms = 0, c2_ms = 0, total_ms = 0;
};

// Loads the three models, allocates the PSRAM buffers and runs the synthetic boot self-test
// (no eye image). False if a model did not load or the self-test is below cos 0.90.
bool iris_v10cam_init();
// True when the three embedded model files match the digests taken at build time.
bool iris_v10cam_models_intact();
// Captures and extracts. 0 with out[] filled, -1 when too few frames gave a vector.
int iris_v10cam_extract(bool enroll, float out[IRIS_V10CAM_DIM], IrisV10camStats *stats);
// Wipes every image, sheet, mask, model input and output buffer used by a request.
void iris_v10cam_wipe();
