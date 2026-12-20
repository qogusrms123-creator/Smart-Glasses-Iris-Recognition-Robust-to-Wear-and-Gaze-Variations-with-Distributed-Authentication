// Fixed internal-RAM arena for mbedTLS (CONFIG_MBEDTLS_CUSTOM_MEM_ALLOC).
// In custom mode ESP-IDF leaves mbedTLS on libc calloc until the application
// registers an allocator, so iris_tls_pool_install() must run before any TLS or
// Wi-Fi security use.
//
// While a session is open, every mbedTLS allocation made by an owner task is
// served from one static arena with its own TLSF heap, so TLS can never fragment
// the system heap and its peak is bounded by the arena size. At session end the
// arena is checked for leaks, wiped, and scanned: session keys, handshake state
// and plaintext shares cannot survive the session. mbedTLS allocations from any
// other task (e.g. the Wi-Fi supplicant) use the normal internal heap.
//
// With IRIS_TLS_POOL_PSRAM the arena is taken from PSRAM once, at install, and
// kept for the life of the device. PSRAM is reached through the data cache, so
// the wipe is written back to PSRAM and the cache lines invalidated before the
// scan: the residue check reads the PSRAM contents, not stale cache lines.
#include "iris_tls_pool.h"
#include <string.h>
#include "sdkconfig.h"

#ifndef IRIS_TLS_POOL_PSRAM
#define IRIS_TLS_POOL_PSRAM 0
#endif

#if CONFIG_MBEDTLS_CUSTOM_MEM_ALLOC
#include "esp_heap_caps.h"
#include "mbedtls/platform.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "multi_heap.h"

#ifndef IRIS_TLS_POOL_BYTES
#define IRIS_TLS_POOL_BYTES (64 * 1024)
#endif
#define POOL_ALIGN 64   // a multiple of the ESP32-S3 data cache line
_Static_assert(IRIS_TLS_POOL_BYTES % POOL_ALIGN == 0, "pool size must be a multiple of 64 bytes");

#if IRIS_TLS_POOL_PSRAM
#include "esp_cache.h"
static uint8_t *pool_mem;   // PSRAM, allocated by iris_tls_pool_install()
#else
static uint8_t pool_storage[IRIS_TLS_POOL_BYTES] __attribute__((aligned(POOL_ALIGN)));
static uint8_t *pool_mem = pool_storage;
#endif
static multi_heap_handle_t pool;
static portMUX_TYPE pool_lock = portMUX_INITIALIZER_UNLOCKED;
static TaskHandle_t owners[IRIS_TLS_POOL_MAX_OWNERS];
static size_t owner_count;
static size_t initial_free;
static size_t failures;

static bool owned_by_current_task(void)
{
    if (!pool) return false;
    const TaskHandle_t self = xTaskGetCurrentTaskHandle();
    for (size_t i = 0; i < owner_count; ++i) {
        if (owners[i] == self) return true;
    }
    return false;
}

static bool in_pool(const void *ptr)
{
    const uint8_t *p = ptr;
    return pool_mem && p >= pool_mem && p < pool_mem + IRIS_TLS_POOL_BYTES;
}

static void *iris_tls_calloc(size_t n, size_t size)
{
    size_t bytes;
    if (__builtin_mul_overflow(n, size, &bytes)) return NULL;
    if (owned_by_current_task()) {
        portENTER_CRITICAL(&pool_lock);
        void *p = pool ? multi_heap_malloc(pool, bytes) : NULL;
        if (!p) ++failures;
        portEXIT_CRITICAL(&pool_lock);
        if (p) memset(p, 0, bytes);
        return p;   // no fallback: the bound and the wipe guarantee hold for every session allocation
    }
    return heap_caps_calloc(n, size, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
}

static void iris_tls_free(void *ptr)
{
    if (!ptr) return;
    if (in_pool(ptr)) {
        portENTER_CRITICAL(&pool_lock);
        if (pool) multi_heap_free(pool, ptr);   // after session end the arena is already wiped
        portEXIT_CRITICAL(&pool_lock);
        return;
    }
    heap_caps_free(ptr);
}

size_t iris_tls_pool_capacity(void) { return IRIS_TLS_POOL_BYTES; }

bool iris_tls_pool_in_psram(void) { return IRIS_TLS_POOL_PSRAM != 0; }

esp_err_t iris_tls_pool_install(void)
{
#if IRIS_TLS_POOL_PSRAM
    if (!pool_mem) {
        pool_mem = heap_caps_aligned_calloc(POOL_ALIGN, 1, IRIS_TLS_POOL_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (!pool_mem) return ESP_ERR_NO_MEM;
    }
#endif
    return mbedtls_platform_set_calloc_free(iris_tls_calloc, iris_tls_free) == 0 ? ESP_OK : ESP_FAIL;
}

esp_err_t iris_tls_pool_begin(const TaskHandle_t *tasks, size_t count)
{
    if (!tasks || !count || count > IRIS_TLS_POOL_MAX_OWNERS) return ESP_ERR_INVALID_ARG;
    if (pool) return ESP_ERR_INVALID_STATE;
    if (!pool_mem) return ESP_ERR_INVALID_STATE;
    memset(pool_mem, 0, IRIS_TLS_POOL_BYTES);
    multi_heap_handle_t heap = multi_heap_register(pool_mem, IRIS_TLS_POOL_BYTES);
    if (!heap) return ESP_FAIL;
    portENTER_CRITICAL(&pool_lock);
    memcpy(owners, tasks, count * sizeof *tasks);
    owner_count = count;
    failures = 0;
    initial_free = multi_heap_free_size(heap);
    pool = heap;
    portEXIT_CRITICAL(&pool_lock);
    return ESP_OK;
}

esp_err_t iris_tls_pool_end(iris_tls_pool_stats *stats)
{
    return iris_tls_pool_end_inspect(stats, NULL, NULL);
}

esp_err_t iris_tls_pool_end_inspect(iris_tls_pool_stats *stats, iris_tls_pool_inspect_fn inspect, void *context)
{
    if (!pool) return ESP_ERR_INVALID_STATE;
    portENTER_CRITICAL(&pool_lock);
    const multi_heap_handle_t heap = pool;
    pool = NULL;
    owner_count = 0;
    portEXIT_CRITICAL(&pool_lock);
    iris_tls_pool_stats s = {
        .capacity = IRIS_TLS_POOL_BYTES,
        .peak = initial_free - multi_heap_minimum_free_size(heap),
        .leaked = initial_free - multi_heap_free_size(heap),
        .failures = failures,
    };
    if (inspect) inspect(pool_mem, IRIS_TLS_POOL_BYTES, context);   // arena as the session left it
    volatile uint8_t *p = pool_mem;
    for (size_t i = 0; i < IRIS_TLS_POOL_BYTES; ++i) p[i] = 0;
#if IRIS_TLS_POOL_PSRAM
    // Push the zeros out to PSRAM and drop the cached copy, so the scan below
    // reads PSRAM itself. A failure here counts the whole arena as residue.
    if (esp_cache_msync(pool_mem, IRIS_TLS_POOL_BYTES,
                        ESP_CACHE_MSYNC_FLAG_DIR_C2M | ESP_CACHE_MSYNC_FLAG_INVALIDATE) != ESP_OK) {
        s.residue = IRIS_TLS_POOL_BYTES;
        if (stats) *stats = s;
        return ESP_FAIL;
    }
#endif
    for (size_t i = 0; i < IRIS_TLS_POOL_BYTES; ++i) s.residue += p[i] != 0;
    if (stats) *stats = s;
    return ESP_OK;
}

#else  // !CONFIG_MBEDTLS_CUSTOM_MEM_ALLOC

size_t iris_tls_pool_capacity(void) { return 0; }

bool iris_tls_pool_in_psram(void) { return false; }

esp_err_t iris_tls_pool_install(void) { return ESP_ERR_NOT_SUPPORTED; }

esp_err_t iris_tls_pool_begin(const TaskHandle_t *tasks, size_t count)
{
    (void)tasks;
    (void)count;
    return ESP_ERR_NOT_SUPPORTED;
}

esp_err_t iris_tls_pool_end(iris_tls_pool_stats *stats)
{
    if (stats) memset(stats, 0, sizeof *stats);
    return ESP_ERR_NOT_SUPPORTED;
}

esp_err_t iris_tls_pool_end_inspect(iris_tls_pool_stats *stats, iris_tls_pool_inspect_fn inspect, void *context)
{
    (void)inspect;
    (void)context;
    return iris_tls_pool_end(stats);
}

#endif
