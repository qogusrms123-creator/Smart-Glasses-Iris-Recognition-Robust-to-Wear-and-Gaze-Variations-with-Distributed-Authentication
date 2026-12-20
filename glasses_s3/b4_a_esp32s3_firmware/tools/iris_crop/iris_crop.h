#ifndef IRIS_CROP_H
#define IRIS_CROP_H
#include <stddef.h>
#include <stdint.h>
#ifdef _WIN32
#define IRIS_API __declspec(dllexport)
#else
#define IRIS_API
#endif
#ifdef __cplusplus
extern "C" {
#endif
/* Read-only GRAY8 input. Caller owns nonoverlapping workspace; no heap allocations.
 * Coordinates/radii refer to the supplied image. Angles are radians.
 * 1=detected, 0=uncertain (result cleared), -1=invalid buffers/geometry.
 * Workspace is reusable between calls; use separate workspace per concurrent call.
 * Detection is a heuristic, not a liveness or authentication test. */
typedef struct {
    float cx, cy, pupil_radius, rx, ry, angle, confidence;
    int x, y, size;
} IrisCrop;
IRIS_API size_t iris_crop_workspace_bytes(void);
IRIS_API int iris_crop_detect(const uint8_t *gray, int width, int height, int stride,
                              void *workspace, size_t workspace_bytes, IrisCrop *out);
#ifdef __cplusplus
}
#endif
#endif
