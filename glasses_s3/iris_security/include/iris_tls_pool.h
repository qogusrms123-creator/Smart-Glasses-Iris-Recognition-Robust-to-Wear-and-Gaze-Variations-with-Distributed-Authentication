#ifndef IRIS_TLS_POOL_H
#define IRIS_TLS_POOL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#ifdef __cplusplus
extern "C" {
#endif

enum { IRIS_TLS_POOL_MAX_OWNERS = 4 };

typedef struct {
    size_t capacity;   // arena bytes
    size_t peak;       // highest arena use during the session, including heap metadata
    size_t leaked;     // bytes still allocated at session end (0 expected)
    size_t failures;   // allocations refused because the arena was full
    size_t residue;    // nonzero bytes after the wipe (0 expected)
} iris_tls_pool_stats;

// Available only with CONFIG_MBEDTLS_CUSTOM_MEM_ALLOC; otherwise ESP_ERR_NOT_SUPPORTED.
// begin: fresh arena; mbedTLS allocations by the listed tasks come from it.
// end: stop serving, record stats, wipe and scan the arena. Call after every
// TLS connection of the session has been closed.
size_t iris_tls_pool_capacity(void);
// true when the arena lives in PSRAM (IRIS_TLS_POOL_PSRAM build).
bool iris_tls_pool_in_psram(void);
// Register the pool allocator with mbedTLS. Call once at startup, before any TLS
// or Wi-Fi security use. Allocations outside a session go to the internal heap.
// In a PSRAM build this also takes the arena from PSRAM (ESP_ERR_NO_MEM if not).
esp_err_t iris_tls_pool_install(void);
esp_err_t iris_tls_pool_begin(const TaskHandle_t *tasks, size_t count);
esp_err_t iris_tls_pool_end(iris_tls_pool_stats *stats);
// Lab measurement: like iris_tls_pool_end, but first hands the arena, as the
// session left it, to inspect (before the wipe). inspect must not allocate.
typedef void (*iris_tls_pool_inspect_fn)(const uint8_t *arena, size_t bytes, void *context);
esp_err_t iris_tls_pool_end_inspect(iris_tls_pool_stats *stats, iris_tls_pool_inspect_fn inspect, void *context);

#ifdef __cplusplus
}
#endif
#endif
