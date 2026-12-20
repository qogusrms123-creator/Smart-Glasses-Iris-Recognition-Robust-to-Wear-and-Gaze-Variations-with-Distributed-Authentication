// TLS RAM and fragmentation lab (IRIS_SECURITY_TLS_LAB, on top of the hardened lab).
//
// Sends the three shares of a protected template to three mutual-TLS receivers
// (full_lab/mtls_servers.py on the Mac) and measures internal RAM, the largest
// free internal block, per-connection time and, in pool builds, the TLS arena.
//
// Phases, all over real mutual TLS:
//   full       IRIS_TLS_LAB_FULL_RUNS complete requests: fixture JPEG -> B4 A ->
//              template -> shares -> sequential TLS (iris_authenticate)
//   seq        IRIS_TLS_LAB_RUNS transport-only requests: fresh request and fresh
//              shares of one held template, three sequential connections
//   conc       the same with three persistent worker tasks connecting at once
// Residue probe: after every request the free blocks of every heap (internal and
// PSRAM) are searched for that request's secrets: the three plaintext shares, the
// request nonce, the device private key scalar (both byte orders) and a slice of
// its PEM text. In pool builds the arena is also searched just before its wipe,
// to show what the wipe removed. IRIS_TLS_RESIDUE lines report the counts.
// The full phase runs the product's request path: settings from iris_secrets
// (iris_esp_delivery_open, receiver host replaced by the lab peer) and
// iris_esp_authenticate_pooled. The mbedTLS allocator is chosen at build time (internal heap, PSRAM or the
// secure pool); see full_lab/build_hardened.sh tls.
// Network: the board runs a lab access point and the Mac joins it (default), or
// with IRIS_TLS_LAB_STA the board joins an existing network (credentials and
// server address from glasses_s3/.full_lab_secrets/wifi_sta_lab.h, written by the user).
#include <cstdio>
#include <cstring>
#include "esp_heap_caps.h"
#include "esp_memory_utils.h"
#include "esp_random.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "mbedtls/ecp.h"
#include "mbedtls/pk.h"
#include "mbedtls/platform.h"
#include "iris_hardened_lab.h"
#include "iris_tls_pool.h"
#ifdef IRIS_TLS_LAB_STA
#include "wifi_sta_lab.h"
#else
#include "wifi_config.h"
#endif

#ifndef IRIS_TLS_LAB_RUNS
#define IRIS_TLS_LAB_RUNS 50
#endif
#ifndef IRIS_TLS_LAB_FULL_RUNS
#define IRIS_TLS_LAB_FULL_RUNS 3
#endif
#ifndef IRIS_TLS_LAB_ALLOC
#define IRIS_TLS_LAB_ALLOC "unknown"
#endif
#ifndef IRIS_TLS_LAB_FAULT_RUNS
#define IRIS_TLS_LAB_FAULT_RUNS 5
#endif

using namespace iris_lab;

namespace {
constexpr uint16_t BASE_PORT = 8441;
constexpr uint32_t WORKER_STACK = 10 * 1024;

char peer_ip[16];
// Same loader and request path as the product (iris_esp_delivery_open,
// iris_esp_authenticate_pooled); only the receiver host is replaced by the
// address the lab finds at run time.
iris_esp_delivery delivery{};
const char *device_key = nullptr;
bool pool_mode = false;

struct Timing {
    int64_t us[IRIS_SHARE_COUNT];
    int rc[IRIS_SHARE_COUNT];
};

// ---------- residue probe ----------
enum Kind { SHARE, NONCE, KEY, PEM, KINDS };
struct Pattern {
    uint8_t bytes[32];
    uint8_t len, kind;
    uint32_t head;
};
// Held in .bss, never in a heap block, so the probe cannot find its own copy.
Pattern patterns[8];
size_t fixed_patterns = 0, pattern_count = 0;   // key patterns first, then this request's
bool first_byte[256];

struct Hits {
    uint32_t internal[KINDS], psram[KINDS];
    size_t scanned_internal, scanned_psram, blocks;
    bool truncated;
    int64_t us;
};
struct FreeBlock {
    const uint8_t *ptr;
    size_t size;
};
constexpr size_t MAX_FREE_BLOCKS = 384;
FreeBlock free_blocks[MAX_FREE_BLOCKS];
size_t free_count;
bool free_truncated;

void refresh_first_bytes()
{
    std::memset(first_byte, 0, sizeof first_byte);
    for (size_t i = 0; i < pattern_count; ++i) first_byte[patterns[i].bytes[0]] = true;
}

void add_pattern(const uint8_t *bytes, size_t len, Kind kind)
{
    if (pattern_count == sizeof patterns / sizeof *patterns || len < 4 || len > sizeof patterns[0].bytes) return;
    Pattern &p = patterns[pattern_count++];
    std::memcpy(p.bytes, bytes, len);
    p.len = static_cast<uint8_t>(len);
    p.kind = static_cast<uint8_t>(kind);
    std::memcpy(&p.head, bytes, sizeof p.head);
    refresh_first_bytes();
}

void reset_request_patterns()
{
    iris_secure_clear(&patterns[fixed_patterns], (pattern_count - fixed_patterns) * sizeof(Pattern));
    pattern_count = fixed_patterns;
    refresh_first_bytes();
}

void add_request_patterns(const iris_request *request, const uint8_t *const shares[], size_t count)
{
    add_pattern(request->nonce, IRIS_NONCE_BYTES, NONCE);
    for (size_t i = 0; i < count; ++i) add_pattern(shares[i], IRIS_TEMPLATE_BYTES, SHARE);
}

// Count pattern occurrences in [mem, mem + bytes). Yields now and then so a long
// PSRAM scan cannot starve the idle task.
void scan_region(const uint8_t *mem, size_t bytes, uint32_t *hits, bool yield)
{
    for (size_t i = 0; i + 4 <= bytes; ++i) {
        if (yield && (i & 0x3FFFF) == 0x3FFFF) vTaskDelay(1);
        if (!first_byte[mem[i]]) continue;
        uint32_t head;
        std::memcpy(&head, mem + i, sizeof head);
        for (size_t k = 0; k < pattern_count; ++k) {
            const Pattern &p = patterns[k];
            if (head == p.head && i + p.len <= bytes && std::memcmp(mem + i, p.bytes, p.len) == 0) ++hits[p.kind];
        }
    }
}

// The heap lock is a critical section: list the free blocks under it, scan after.
bool collect_free(walker_heap_into_t, walker_block_info_t block, void *)
{
    if (block.used || block.size < 4) return true;
    if (free_count == MAX_FREE_BLOCKS) {
        free_truncated = true;
        return true;
    }
    free_blocks[free_count++] = {static_cast<const uint8_t *>(block.ptr), block.size};
    return true;
}

Hits scan_free_heap()
{
    Hits h{};
    const int64_t start = esp_timer_get_time();
    free_count = 0;
    free_truncated = false;
    heap_caps_walk(MALLOC_CAP_8BIT, collect_free, nullptr);
    for (size_t i = 0; i < free_count; ++i) {
        const bool psram = esp_ptr_external_ram(free_blocks[i].ptr);
        scan_region(free_blocks[i].ptr, free_blocks[i].size, psram ? h.psram : h.internal, true);
        (psram ? h.scanned_psram : h.scanned_internal) += free_blocks[i].size;
    }
    h.blocks = free_count;
    h.truncated = free_truncated;
    h.us = esp_timer_get_time() - start;
    return h;
}

void inspect_arena(const uint8_t *arena, size_t bytes, void *context)
{
    scan_region(arena, bytes, static_cast<uint32_t *>(context), false);
}

int lab_rng(void *, unsigned char *out, size_t bytes)
{
    esp_fill_random(out, bytes);
    return 0;
}

// Device key patterns: the P-256 scalar as written (big-endian) and as mbedTLS
// keeps it in memory (little-endian limbs), and 32 bytes of the PEM text that
// encode it (PKCS#8 body characters 49-79, across the first line break).
size_t add_key_patterns()
{
    const size_t before = pattern_count;
    const char *body = std::strchr(device_key, '\n');
    if (body && std::strlen(body + 1) >= 81 && body[1 + 64] == '\n')
        add_pattern(reinterpret_cast<const uint8_t *>(body + 1 + 49), 32, PEM);
    mbedtls_pk_context pk;
    mbedtls_pk_init(&pk);
    uint8_t d[32] = {0}, reversed[32];
    size_t len = 0;
    int rc = mbedtls_pk_parse_key(&pk, reinterpret_cast<const unsigned char *>(device_key), std::strlen(device_key) + 1,
                                  nullptr, 0, lab_rng, nullptr);
    if (rc == 0 && mbedtls_pk_get_type(&pk) == MBEDTLS_PK_ECKEY)
        rc = mbedtls_ecp_write_key_ext(mbedtls_pk_ec(pk), &len, d, sizeof d);
    else if (rc == 0)
        rc = -1;
    mbedtls_pk_free(&pk);
    if (rc == 0 && len == sizeof d) {
        for (size_t i = 0; i < sizeof d; ++i) reversed[i] = d[sizeof d - 1 - i];
        add_pattern(d, sizeof d, KEY);
        add_pattern(reversed, sizeof reversed, KEY);
    }
    iris_secure_clear(d, sizeof d);
    iris_secure_clear(reversed, sizeof reversed);
    fixed_patterns = pattern_count;
    return pattern_count - before;
}

// Zero the free heap once at setup, so later hits come from the requests and not
// from boot or key loading. Keeps a little internal RAM free for system tasks.
void scrub_free_heap()
{
    static void *held[256];
    size_t n = 0;
    const uint32_t kinds[] = {MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT};
    for (uint32_t caps : kinds) {
        const size_t keep = (caps & MALLOC_CAP_INTERNAL) ? 8192 : 0;
        while (n < sizeof held / sizeof *held) {
            const size_t largest = heap_caps_get_largest_free_block(caps);
            const size_t total = heap_caps_get_free_size(caps);
            if (largest < 64 || total < keep + largest) break;
            void *block = heap_caps_malloc(largest, caps);
            if (!block) break;
            std::memset(block, 0, largest);
            held[n++] = block;
        }
    }
    while (n) heap_caps_free(held[--n]);
}

void print_hits(const char *head, const Hits &h, const uint32_t *pre)
{
    std::printf("%s share=%lu/%lu nonce=%lu/%lu key=%lu/%lu pem=%lu/%lu", head,
                (unsigned long)h.internal[SHARE], (unsigned long)h.psram[SHARE], (unsigned long)h.internal[NONCE],
                (unsigned long)h.psram[NONCE], (unsigned long)h.internal[KEY], (unsigned long)h.psram[KEY],
                (unsigned long)h.internal[PEM], (unsigned long)h.psram[PEM]);
    if (pre)
        std::printf(" pre_wipe=%lu,%lu,%lu,%lu", (unsigned long)pre[SHARE], (unsigned long)pre[NONCE],
                    (unsigned long)pre[KEY], (unsigned long)pre[PEM]);
    std::printf(" scanned=%zu/%zu blocks=%zu truncated=%d scan_ms=%lld\n", h.scanned_internal, h.scanned_psram,
                h.blocks, h.truncated, (long long)(h.us / 1000));
}

struct ResiduePhase {
    int runs = 0, truncated = 0;
    int any[KINDS] = {}, pre_any[KINDS] = {};
    uint32_t max[KINDS] = {};
};

void record_residue(ResiduePhase &r, const char *phase, int run, const Hits &h, const uint32_t *pre)
{
    char head[96];
    std::snprintf(head, sizeof head, "IRIS_TLS_RESIDUE alloc=%s phase=%s run=%d", IRIS_TLS_LAB_ALLOC, phase, run);
    print_hits(head, h, pre);
    r.runs++;
    r.truncated += h.truncated;
    for (int k = 0; k < KINDS; ++k) {
        const uint32_t total = h.internal[k] + h.psram[k];
        r.any[k] += total != 0;
        if (r.max[k] < total) r.max[k] = total;
        if (pre) r.pre_any[k] += pre[k] != 0;
    }
}

void print_residue_phase(const ResiduePhase &r, const char *phase)
{
    std::printf("IRIS_TLS_RESIDUE_PHASE alloc=%s phase=%s runs=%d share_runs=%d nonce_runs=%d key_runs=%d pem_runs=%d "
                "share_max=%lu nonce_max=%lu key_max=%lu pem_max=%lu pre_share_runs=%d pre_nonce_runs=%d "
                "pre_key_runs=%d pre_pem_runs=%d truncated_runs=%d\n",
                IRIS_TLS_LAB_ALLOC, phase, r.runs, r.any[SHARE], r.any[NONCE], r.any[KEY], r.any[PEM],
                (unsigned long)r.max[SHARE], (unsigned long)r.max[NONCE], (unsigned long)r.max[KEY],
                (unsigned long)r.max[PEM], r.pre_any[SHARE], r.pre_any[NONCE], r.pre_any[KEY], r.pre_any[PEM],
                r.truncated);
}

size_t internal_largest() { return heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT); }

// remaining_ms caps each network wait (the product passes the request's time left);
// the transport-only phases use the plain 5 s wait.
int timed_send(Timing &t, const iris_request *request, unsigned recipient, const uint8_t *share,
               uint64_t remaining_ms = UINT64_MAX)
{
    const int64_t start = esp_timer_get_time();
    const int rc = iris_esp_send_tls_within(&delivery.transport, request, recipient, share, remaining_ms);
    t.us[recipient] = esp_timer_get_time() - start;
    t.rc[recipient] = rc;
    return rc;
}

#ifdef IRIS_TLS_LAB_FAULTS
// Wi-Fi drop case: DROP_AFTER_MS after the send to drop_recipient starts (inside the
// TLS handshake, which takes about 0.8 s), a helper task stops the radio. The case
// waits for `dropped` before it starts the radio again.
constexpr uint32_t DROP_AFTER_MS = 300;
int drop_recipient = -1;
SemaphoreHandle_t dropped;

void drop_wifi(void *)
{
    vTaskDelay(pdMS_TO_TICKS(DROP_AFTER_MS));
    const esp_err_t rc = esp_wifi_stop();
    std::printf("IRIS_TLS_WIFI_DROP stop=%d\n", rc == ESP_OK);
    xSemaphoreGive(dropped);
    vTaskDelete(nullptr);
}
#endif

// iris_auth_ops.send_within receives the Lab; its user field holds the Timing.
int lab_send(void *context, const iris_request *request, unsigned recipient, const uint8_t *share,
             uint64_t remaining_ms)
{
    auto &lab = *static_cast<Lab *>(context);
    if (recipient == 0) add_pattern(request->nonce, IRIS_NONCE_BYTES, NONCE);
    add_pattern(share, IRIS_TEMPLATE_BYTES, SHARE);
#ifdef IRIS_TLS_LAB_FAULTS
    if (static_cast<int>(recipient) == drop_recipient &&
        xTaskCreate(drop_wifi, "wifi_drop", 3072, nullptr, 5, nullptr) != pdPASS) xSemaphoreGive(dropped);
#endif
    return timed_send(*static_cast<Timing *>(lab.user), request, recipient, share, remaining_ms);
}

// ---------- concurrent workers ----------
struct Job {
    const iris_request *request;
    const uint8_t *share;
    Timing *timing;
};
TaskHandle_t workers[IRIS_SHARE_COUNT];
Job jobs[IRIS_SHARE_COUNT];
EventGroupHandle_t done_bits;
size_t worker_stack_min[IRIS_SHARE_COUNT];

void worker(void *arg)
{
    const unsigned index = static_cast<unsigned>(reinterpret_cast<uintptr_t>(arg));
    while (true) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        const Job &job = jobs[index];
        if (!job.request) break;
        timed_send(*job.timing, job.request, index, job.share);
        worker_stack_min[index] = uxTaskGetStackHighWaterMark(nullptr);
        xEventGroupSetBits(done_bits, 1u << index);
    }
    xEventGroupSetBits(done_bits, 1u << index);
    vTaskDelete(nullptr);
}

bool start_workers()
{
    done_bits = xEventGroupCreate();
    for (unsigned i = 0; i < IRIS_SHARE_COUNT; ++i) {
        if (xTaskCreatePinnedToCore(worker, "iris_tls", WORKER_STACK, reinterpret_cast<void *>(uintptr_t{i}),
                                    5, &workers[i], i % 2) != pdPASS) return false;
    }
    return done_bits != nullptr;
}

void stop_workers()
{
    for (unsigned i = 0; i < IRIS_SHARE_COUNT; ++i) {
        jobs[i] = {};
        xTaskNotifyGive(workers[i]);
    }
    xEventGroupWaitBits(done_bits, 0x7, pdTRUE, pdTRUE, pdMS_TO_TICKS(5000));
    vTaskDelay(pdMS_TO_TICKS(50));   // let the idle task free the worker stacks
    vEventGroupDelete(done_bits);
}

int send_concurrent(const iris_request *request, const iris_share_set shares, Timing &t)
{
    for (unsigned i = 0; i < IRIS_SHARE_COUNT; ++i) {
        jobs[i] = {request, shares[i], &t};
        xTaskNotifyGive(workers[i]);
    }
    const EventBits_t bits = xEventGroupWaitBits(done_bits, 0x7, pdTRUE, pdTRUE, pdMS_TO_TICKS(20000));
    if (bits != 0x7) return -1;
    for (int rc : t.rc) if (rc != 0) return -1;
    return 0;
}

// ---------- statistics ----------
struct Phase {
    const char *name;
    int runs = 0, ok = 0;
    size_t internal_min = SIZE_MAX, largest_min = SIZE_MAX, largest_first = 0, largest_last = 0;
    int64_t conn_us_sum = 0, conn_us_max = 0;
    int conn_count = 0;
    size_t pool_peak = 0, pool_leak = 0, pool_residue = 0, pool_failures = 0;
};

void record(Phase &p, int run, bool ok, const iris_ram_probe &probe, const Timing &t,
            const iris_tls_pool_stats &pool)
{
    const size_t largest = internal_largest();
    p.runs++;
    p.ok += ok;
    if (p.internal_min > probe.min_free.internal) p.internal_min = probe.min_free.internal;
    if (p.largest_min > largest) p.largest_min = largest;
    if (run == 0) p.largest_first = largest;
    p.largest_last = largest;
    for (unsigned i = 0; i < IRIS_SHARE_COUNT; ++i) {
        if (t.us[i] <= 0) continue;
        p.conn_us_sum += t.us[i];
        p.conn_count++;
        if (p.conn_us_max < t.us[i]) p.conn_us_max = t.us[i];
    }
    if (p.pool_peak < pool.peak) p.pool_peak = pool.peak;
    if (p.pool_leak < pool.leaked) p.pool_leak = pool.leaked;
    if (p.pool_residue < pool.residue) p.pool_residue = pool.residue;
    p.pool_failures += pool.failures;
    std::printf("IRIS_TLS_RUN alloc=%s phase=%s run=%d ok=%d conn_ms=%lld,%lld,%lld rc=%d,%d,%d internal_start=%zu "
                "internal_min=%zu largest_after=%zu stack_min=%zu pool_peak=%zu pool_leak=%zu pool_residue=%zu "
                "pool_fail=%zu\n", IRIS_TLS_LAB_ALLOC, p.name, run, ok, (long long)(t.us[0] / 1000),
                (long long)(t.us[1] / 1000), (long long)(t.us[2] / 1000), t.rc[0], t.rc[1], t.rc[2],
                probe.start_free.internal, probe.min_free.internal, largest, probe.task_stack_min_free,
                pool.peak, pool.leaked, pool.residue, pool.failures);
}

void print_phase(const Phase &p)
{
    std::printf("IRIS_TLS_PHASE alloc=%s phase=%s runs=%d ok=%d internal_min=%zu largest_min=%zu largest_first=%zu "
                "largest_last=%zu conn_ms_avg=%lld conn_ms_max=%lld pool_capacity=%zu pool_peak_max=%zu "
                "pool_leak_max=%zu pool_residue_max=%zu pool_failures=%zu\n",
                IRIS_TLS_LAB_ALLOC, p.name, p.runs, p.ok, p.internal_min == SIZE_MAX ? 0 : p.internal_min,
                p.largest_min == SIZE_MAX ? 0 : p.largest_min, p.largest_first, p.largest_last,
                (long long)(p.conn_count ? p.conn_us_sum / p.conn_count / 1000 : 0),
                (long long)(p.conn_us_max / 1000), iris_tls_pool_capacity(), p.pool_peak, p.pool_leak,
                p.pool_residue, p.pool_failures);
}

void pool_begin(const TaskHandle_t *tasks, size_t count)
{
    if (pool_mode) ESP_ERROR_CHECK(iris_tls_pool_begin(tasks, count));
}

iris_tls_pool_stats pool_end(uint32_t pre_wipe[KINDS])
{
    iris_tls_pool_stats s{};
    if (pool_mode) iris_tls_pool_end_inspect(&s, inspect_arena, pre_wipe);
    return s;
}

ResiduePhase residue_full, residue_seq, residue_conc;

// Controls, run once at setup before the radio starts.
//  plain:   a known value written to a heap block in internal RAM and in PSRAM,
//           freed without wiping. The scan must find both, or the probe is broken.
//  library: inside a TLS session, an mbedTLS allocation holding a known value is
//           freed without wiping, as a library that forgets to zeroize would do.
//           With the internal or PSRAM allocator the value stays in the freed heap;
//           with the secure pool it is in the arena before the wipe and gone after.
bool residue_controls()
{
    uint8_t value[IRIS_TEMPLATE_BYTES];
    esp_fill_random(value, sizeof value);
    add_pattern(value, sizeof value, SHARE);
    const uint32_t kinds[] = {MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT};
    for (uint32_t caps : kinds) {
        auto *block = static_cast<uint8_t *>(heap_caps_malloc(256, caps));
        if (!block) continue;
        std::memcpy(block + 64, value, sizeof value);   // past the free-list pointers
        heap_caps_free(block);
    }
    const Hits plain = scan_free_heap();
    reset_request_patterns();

    esp_fill_random(value, sizeof value);
    add_pattern(value, sizeof value, SHARE);
    uint32_t pre_wipe[KINDS] = {};
    const TaskHandle_t self = xTaskGetCurrentTaskHandle();
    pool_begin(&self, 1);
    auto *block = static_cast<uint8_t *>(mbedtls_calloc(1, 256));
    if (block) {
        std::memcpy(block + 64, value, sizeof value);
        mbedtls_free(block);
    }
    pool_end(pre_wipe);
    const Hits library = scan_free_heap();
    reset_request_patterns();
    iris_secure_clear(value, sizeof value);
    std::printf("IRIS_TLS_RESIDUE_CONTROL alloc=%s plain=%lu/%lu library_freed=%lu/%lu library_pre_wipe=%lu "
                "library_alloc=%d\n", IRIS_TLS_LAB_ALLOC, (unsigned long)plain.internal[SHARE],
                (unsigned long)plain.psram[SHARE], (unsigned long)library.internal[SHARE],
                (unsigned long)library.psram[SHARE], (unsigned long)pre_wipe[SHARE], block != nullptr);
    return plain.internal[SHARE] > 0 && plain.psram[SHARE] > 0 && block != nullptr;
}

// ---------- network ----------
#ifndef IRIS_TLS_LAB_STA
esp_netif_t *lab_ap = nullptr;

bool wait_peer_ap(esp_netif_t *ap)
{
    std::printf("IRIS_TLS_WAIT_PEER ssid=%s\n", IRIS_WIFI_SSID);
    for (int second = 0; second < 300; ++second) {
        wifi_sta_list_t list{};
        if (esp_wifi_ap_get_sta_list(&list) == ESP_OK && list.num > 0) {
            esp_netif_pair_mac_ip_t pair{};
            std::memcpy(pair.mac, list.sta[0].mac, sizeof pair.mac);
            if (esp_netif_dhcps_get_clients_by_mac(ap, 1, &pair) == ESP_OK && pair.ip.addr != 0) {
                esp_ip4addr_ntoa(&pair.ip, peer_ip, sizeof peer_ip);
                return true;
            }
        }
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
    return false;
}
#endif

#ifdef IRIS_TLS_LAB_STA
bool join_sta()
{
    esp_netif_t *netif = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    for (int second = 0; second < 60; ++second) {
        if (second % 5 == 0) esp_wifi_connect();
        esp_netif_ip_info_t ip{};
        if (netif && esp_netif_get_ip_info(netif, &ip) == ESP_OK && ip.ip.addr != 0) {
            std::snprintf(peer_ip, sizeof peer_ip, "%s", IRIS_LAB_SERVER_IP);
            return true;
        }
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
    return false;
}
#endif

bool start_network()
{
#ifdef IRIS_TLS_LAB_STA
    wifi_config_t sta{};
    std::strncpy(reinterpret_cast<char *>(sta.sta.ssid), IRIS_LAB_STA_SSID, sizeof sta.sta.ssid);
    std::strncpy(reinterpret_cast<char *>(sta.sta.password), IRIS_LAB_STA_PASSWORD, sizeof sta.sta.password);
    if (esp_wifi_set_config(WIFI_IF_STA, &sta) != ESP_OK) return false;
    return join_sta();
#else
    // Lab access point for the Mac to join. No HTTP server or other listener runs on it.
    if (esp_wifi_stop() != ESP_OK) return false;
    esp_netif_t *ap = lab_ap = esp_netif_create_default_wifi_ap();
    wifi_config_t config{};
    std::strncpy(reinterpret_cast<char *>(config.ap.ssid), IRIS_WIFI_SSID, sizeof config.ap.ssid);
    std::strncpy(reinterpret_cast<char *>(config.ap.password), IRIS_WIFI_PASSWORD, sizeof config.ap.password);
    config.ap.ssid_len = std::strlen(IRIS_WIFI_SSID);
    config.ap.channel = 6;
    config.ap.max_connection = 1;
    config.ap.authmode = WIFI_AUTH_WPA2_PSK;
    if (!ap || esp_wifi_set_mode(WIFI_MODE_AP) != ESP_OK || esp_wifi_set_config(WIFI_IF_AP, &config) != ESP_OK ||
        esp_wifi_start() != ESP_OK) return false;
    return wait_peer_ap(ap);
#endif
}

bool wait_server()
{
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(BASE_PORT);
    inet_pton(AF_INET, peer_ip, &addr.sin_addr);
    for (int second = 0; second < 120; ++second) {
        const int s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        const bool up = s >= 0 && connect(s, reinterpret_cast<sockaddr *>(&addr), sizeof addr) == 0;
        if (s >= 0) close(s);
        if (up) return true;
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
    return false;
}

bool load_identity()
{
    if (iris_esp_delivery_open(&delivery, &keys) != ESP_OK) return false;
    for (auto &endpoint : delivery.transport.endpoint) endpoint.hostname = peer_ip;
    device_key = delivery.transport.client_key_pem;
    return true;
}
void release_identity()
{
    iris_esp_delivery_close(&delivery);
    device_key = nullptr;
}
// ---------- phases ----------
struct FullResult {
    iris_sec_status status;
    bool pool_clean;
    size_t buffer_residue;
    Hits freed;
    int64_t us;                          // whole request
    int64_t send_us[IRIS_SHARE_COUNT];   // each receiver's connection (0 if not reached)
};

bool run_full(Lab &lab, Phase &p, ResiduePhase &rp, int run, uint8_t held[IRIS_TEMPLATE_BYTES], bool &have_template,
              FullResult *result = nullptr)
{
    static iris_auth_workspace workspace;
    static const uint8_t scope[IRIS_SCOPE_BYTES] = {'i', 'r', 'i', 's', '/', 'b', '4', 'a', '/', 't', 'l', 's'};
    Timing t{};
    lab.user = &t;
    iris_request_gate gate{};
    iris_request request{};
    const iris_auth_ops ops = {
        &lab, now_ms, capture, infer, release, mark,
        key_read, iris_esp_hmac, hw_random, nullptr, FRAME_MAX_AGE_MS, false, lab_send,
    };
    uint32_t pre_wipe[KINDS] = {};
    reset_request_patterns();
    ESP_ERROR_CHECK(iris_ram_begin(&lab.probe));
    iris_tls_pool_stats pool{};
    bool pool_clean = false;
    const int64_t start_us = esp_timer_get_time();
    iris_sec_status status = iris_issue(&gate, &request, scope, 1, IRIS_VERIFY, now_ms(&lab), REQUEST_LIFETIME_MS,
                                        hw_random, &lab);
    if (status == IRIS_SEC_OK)
        status = iris_esp_authenticate_pooled(&gate, &request, &ops, &workspace, &pool, &pool_clean,
                                              pool_mode ? inspect_arena : nullptr, pre_wipe);
    const int64_t request_us = esp_timer_get_time() - start_us;
    ESP_ERROR_CHECK(iris_ram_finish(&lab.probe));
    if (!lab.released) release(&lab);
    // Hold one template for the transport-only phases (lab only; cleared at the end).
    if (status == IRIS_SEC_OK && !have_template) {
        iris_template_workspace transform{};
        iris_request_gate g{};
        iris_request r{};
        Lab again{lab.model, lab.buffers, lab.fixture, lab.fixture_bytes};
        const iris_auth_ops capture_ops = {
            &again, now_ms, capture, infer, release, nullptr,
            key_read, iris_esp_hmac, hw_random, nullptr, FRAME_MAX_AGE_MS, false,
        };
        if (iris_issue(&g, &r, scope, 1, IRIS_VERIFY, now_ms(&again), REQUEST_LIFETIME_MS, hw_random, &again) ==
                IRIS_SEC_OK &&
            iris_capture_protect(&g, &r, &capture_ops, &transform, held) == IRIS_SEC_OK) have_template = true;
    }
    size_t checked = 0;
    const size_t left = residue(lab, checked);
    scrub_stack();
    const bool ok = status == IRIS_SEC_OK && pool_clean;
    record(p, run, ok, lab.probe, t, pool);
    print_stages(lab, p.name);
    const Hits freed = scan_free_heap();
    record_residue(rp, p.name, run, freed, pool_mode ? pre_wipe : nullptr);
    std::printf("IRIS_TLS_FULL phase=%s run=%d status=%d pool_clean=%d residue_nonzero=%zu residue_checked=%zu "
                "request_ms=%lld\n", p.name, run, static_cast<int>(status), pool_clean, left, checked,
                (long long)(request_us / 1000));
    if (result) *result = {status, pool_clean, left, freed, request_us, {t.us[0], t.us[1], t.us[2]}};
    return ok && left == 0;
}

bool run_transport(Phase &p, int run, const uint8_t held[IRIS_TEMPLATE_BYTES], bool concurrent)
{
    static const uint8_t scope[IRIS_SCOPE_BYTES] = {'i', 'r', 'i', 's', '/', 'b', '4', 'a', '/', 't', 'l', 's'};
    static iris_share_set shares;
    iris_ram_probe probe{};
    Timing t{};
    iris_request_gate gate{};
    iris_request request{};
    uint32_t pre_wipe[KINDS] = {};
    reset_request_patterns();
    ESP_ERROR_CHECK(iris_ram_begin(&probe));
    const TaskHandle_t self = xTaskGetCurrentTaskHandle();
    if (concurrent) pool_begin(workers, IRIS_SHARE_COUNT);
    else pool_begin(&self, 1);
    iris_sec_status status = iris_issue(&gate, &request, scope, 1, IRIS_VERIFY, now_ms(nullptr), REQUEST_LIFETIME_MS,
                                        hw_random, nullptr);
    if (status == IRIS_SEC_OK) status = iris_consume(&gate, &request, now_ms(nullptr));
    if (status == IRIS_SEC_OK) status = iris_split(held, hw_random, nullptr, shares);
    if (status == IRIS_SEC_OK) {
        const uint8_t *const list[IRIS_SHARE_COUNT] = {shares[0], shares[1], shares[2]};
        add_request_patterns(&request, list, IRIS_SHARE_COUNT);
        const int rc = concurrent ? send_concurrent(&request, shares, t)
                                  : [&] {
                                        for (unsigned i = 0; i < IRIS_SHARE_COUNT; ++i)
                                            if (timed_send(t, &request, i, shares[i]) != 0) return -1;
                                        return 0;
                                    }();
        if (rc != 0) status = IRIS_SEC_TRANSPORT;
    }
    iris_secure_clear(shares, sizeof shares);
    iris_secure_clear(&request, sizeof request);
    const iris_tls_pool_stats pool = pool_end(pre_wipe);
    ESP_ERROR_CHECK(iris_ram_finish(&probe));
    record(p, run, status == IRIS_SEC_OK, probe, t, pool);
    record_residue(concurrent ? residue_conc : residue_seq, p.name, run, scan_free_heap(),
                   pool_mode ? pre_wipe : nullptr);
    return status == IRIS_SEC_OK;
}

#ifdef IRIS_TLS_LAB_FAULTS
// ---------- error paths (TLS_LAB_GUIDE.md "오류 경로 실험") ----------
// One receiver is replaced by a faulty stand-in on the Mac (mtls_servers.py --faults)
// for IRIS_TLS_LAB_FAULT_RUNS full product-path requests, then restored for one
// recovery request. Shares go out in order 0, 1, 2 and the request stops at the
// first failure, so a fault at receiver 1 or 2 leaves a partial request on the Mac
// that must expire, never complete; a fault at receiver 0 leaves nothing there.
// drip answers one byte per second (only the absolute send deadline ends it);
// wifi_drop stops the board's radio during receiver 1's handshake, then starts it
// again and waits for the Mac and the receivers before the next request.
struct FaultCase {
    const char *name;
    unsigned recipient;
    uint16_t port;
    bool wifi_drop;
};
constexpr FaultCase FAULT_CASES[] = {
    {"untrusted", 1, BASE_PORT + 10, false}, {"wrong_name", 1, BASE_PORT + 2, false},
    {"reset", 1, BASE_PORT + 11, false},     {"stall", 1, BASE_PORT + 12, false},
    {"refused", 1, BASE_PORT + 13, false},   {"http_error", 1, BASE_PORT + 14, false},
    {"no_response", 1, BASE_PORT + 15, false}, {"drip", 1, BASE_PORT + 17, false},
    {"reset", 0, BASE_PORT + 11, false},     {"stall", 0, BASE_PORT + 12, false},
    {"drip", 0, BASE_PORT + 16, false},
    {"reset", 2, BASE_PORT + 11, false},     {"stall", 2, BASE_PORT + 12, false},
    {"drip", 2, BASE_PORT + 18, false},
    {"wifi_drop", 1, BASE_PORT + 1, true},
};

// After a Wi-Fi drop: radio on, the peer back on the network, the receivers reachable.
bool restart_network()
{
    if (esp_wifi_start() != ESP_OK) return false;
#ifdef IRIS_TLS_LAB_STA
    const bool joined = join_sta();
#else
    const bool joined = wait_peer_ap(lab_ap);
#endif
    const bool ok = joined && wait_server();
    std::printf("IRIS_TLS_WIFI_RESTART ok=%d\n", ok);
    return ok;
}

bool run_faults(IrisModel &model, const IrisBuffers &buffers, const uint8_t *jpeg, size_t bytes,
                uint8_t held[IRIS_TEMPLATE_BYTES], bool &have_template)
{
    const size_t free_before = heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    const size_t largest_before = internal_largest();
    dropped = xSemaphoreCreateBinary();
    Phase recovery{"recovery"};
    ResiduePhase residue_recovery{};
    bool all_ok = dropped != nullptr;
    int index = 0;
    for (const FaultCase &c : FAULT_CASES) {
        char name[24];
        std::snprintf(name, sizeof name, "f_%s_r%u", c.name, c.recipient);
        Phase phase{name};
        ResiduePhase rp{};
        int transport = 0, unclean = 0, secret_runs = 0, buffer_runs = 0, over_lifetime = 0;
        int drops = 0, network_lost = 0;
        int64_t request_max = 0, fail_max = 0;
        delivery.transport.endpoint[c.recipient].port = c.port;
        for (int i = 0; i < IRIS_TLS_LAB_FAULT_RUNS; ++i) {
            Lab lab{model, buffers, jpeg, bytes};
            FullResult r{};
            if (c.wifi_drop) drop_recipient = static_cast<int>(c.recipient);
            run_full(lab, phase, rp, i, held, have_template, &r);
            if (c.wifi_drop) {
                drop_recipient = -1;
                // The drop task ran inside the request unless the request ended before that receiver.
                if (xSemaphoreTake(dropped, pdMS_TO_TICKS(2000)) == pdTRUE) {
                    ++drops;
                    network_lost += !restart_network();
                }
            }
            uint32_t hits = 0;
            for (int k = 0; k < KINDS; ++k) hits += r.freed.internal[k] + r.freed.psram[k];
            transport += r.status == IRIS_SEC_TRANSPORT;
            unclean += !r.pool_clean;
            secret_runs += hits != 0;
            buffer_runs += r.buffer_residue != 0;
            over_lifetime += r.us >= static_cast<int64_t>(REQUEST_LIFETIME_MS) * 1000;
            if (request_max < r.us) request_max = r.us;
            if (fail_max < r.send_us[c.recipient]) fail_max = r.send_us[c.recipient];
        }
        print_phase(phase);
        print_residue_phase(rp, name);
        delivery.transport.endpoint[c.recipient].port = BASE_PORT + c.recipient;
        Lab lab{model, buffers, jpeg, bytes};
        const bool recovered = network_lost == 0 &&
                               run_full(lab, recovery, residue_recovery, index++, held, have_template);
        const bool ok = transport == IRIS_TLS_LAB_FAULT_RUNS && unclean == 0 && secret_runs == 0 &&
                        buffer_runs == 0 && over_lifetime == 0 && recovered &&
                        (!c.wifi_drop || drops == IRIS_TLS_LAB_FAULT_RUNS);
        all_ok = all_ok && ok;
        std::printf("IRIS_TLS_FAULT_CASE alloc=%s case=%s recipient=%u runs=%d transport=%d unclean=%d "
                    "secret_runs=%d buffer_runs=%d over_lifetime=%d drops=%d network_lost=%d request_ms_max=%lld "
                    "fail_ms_max=%lld pool_leak_max=%zu pool_residue_max=%zu recovery=%d result=%s\n",
                    IRIS_TLS_LAB_ALLOC, c.name, c.recipient, IRIS_TLS_LAB_FAULT_RUNS, transport, unclean,
                    secret_runs, buffer_runs, over_lifetime, drops, network_lost, (long long)(request_max / 1000),
                    (long long)(fail_max / 1000), phase.pool_leak, phase.pool_residue, recovered,
                    ok ? "PASS" : "FAIL");
        if (network_lost) break;   // nothing after this can reach the receivers
    }
    print_phase(recovery);
    print_residue_phase(residue_recovery, "recovery");
    std::printf("IRIS_TLS_FAULT_DONE alloc=%s result=%s recovery=%d/%d internal_before=%zu internal_after=%zu "
                "largest_before=%zu largest_after=%zu\n", IRIS_TLS_LAB_ALLOC, all_ok ? "PASS" : "FAIL", recovery.ok,
                recovery.runs, free_before, heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
                largest_before, internal_largest());
    return all_ok;
}
#endif
}

void iris_run_security_fixture(IrisModel &model, const IrisBuffers &buffers, const uint8_t *jpeg, size_t bytes)
{
    // A pool build whose arena cannot be installed must not fall back silently.
    const bool pool_build = iris_tls_pool_capacity() > 0;
    pool_mode = pool_build && iris_tls_pool_install() == ESP_OK;
    Pools before{}, after{};
    bool key_present = false;
    const bool keys_ok = open_keys(before, after, key_present);
    const bool identity = keys_ok && load_identity();
    // Residue baseline, before the radio starts: key patterns, a scan, a scrub of
    // the free heap, and a second scan that should be clean.
    const size_t key_patterns = identity ? add_key_patterns() : 0;
    print_hits("IRIS_TLS_RESIDUE_SETUP stage=before_scrub", scan_free_heap(), nullptr);
    scrub_free_heap();
    print_hits("IRIS_TLS_RESIDUE_SETUP stage=after_scrub", scan_free_heap(), nullptr);
    std::printf("IRIS_TLS_RESIDUE_PATTERNS key=%zu\n", key_patterns);
    const bool controls = key_patterns == 3 && residue_controls();
    const esp_err_t radio = iris_hardened_radio_start(&entropy_active);
    const bool network = radio == ESP_OK && start_network();
    const bool server = network && wait_server();
    const Pools ready = pools();
    std::printf("IRIS_TLS_SETUP alloc=%s keys=%d key_v1=%d identity=%d radio=%d network=%d server=%d peer=%s "
                "internal_free=%zu internal_largest=%zu psram_free=%zu pool_capacity=%zu pool_psram=%d pool_ready=%d runs=%d\n",
                IRIS_TLS_LAB_ALLOC, keys_ok, key_present, identity, radio == ESP_OK, network, server, peer_ip,
                ready.internal, internal_largest(), ready.psram, iris_tls_pool_capacity(), iris_tls_pool_in_psram(),
                pool_mode, IRIS_TLS_LAB_RUNS);
    if (!keys_ok || !key_present || !identity || !server || !entropy_active || pool_build != pool_mode ||
        !controls) {
        std::printf("IRIS_TLS_DONE alloc=%s result=FAIL setup=1\n", IRIS_TLS_LAB_ALLOC);
        return;
    }

    uint8_t held[IRIS_TEMPLATE_BYTES] = {0};
    bool have_template = false;
    Phase full{"full"}, seq{"seq"}, conc{"conc"};
    for (int i = 0; i < IRIS_TLS_LAB_FULL_RUNS; ++i) {
        Lab lab{model, buffers, jpeg, bytes};
        run_full(lab, full, residue_full, i, held, have_template);
    }
    print_phase(full);
    print_residue_phase(residue_full, "full");
    bool faults_ok = true;
#ifdef IRIS_TLS_LAB_FAULTS
    faults_ok = have_template && run_faults(model, buffers, jpeg, bytes, held, have_template);
    if (false) {   // the error-path build skips the seq and conc phases
#else
    if (have_template) {
#endif
        for (int i = 0; i < IRIS_TLS_LAB_RUNS; ++i) run_transport(seq, i, held, false);
        print_phase(seq);
        print_residue_phase(residue_seq, "seq");
        const Pools before_workers = pools();
        if (start_workers()) {
            const Pools with_workers = pools();
            std::printf("IRIS_TLS_WORKERS stack_bytes=%u internal_used=%zu\n", static_cast<unsigned>(WORKER_STACK),
                        before_workers.internal - with_workers.internal);
            for (int i = 0; i < IRIS_TLS_LAB_RUNS; ++i) run_transport(conc, i, held, true);
            std::printf("IRIS_TLS_WORKER_STACK_MIN %zu,%zu,%zu\n", worker_stack_min[0], worker_stack_min[1],
                        worker_stack_min[2]);
            stop_workers();
            // The worker stacks are free blocks now; search them for the last request.
            print_hits("IRIS_TLS_RESIDUE_WORKERS_FREED", scan_free_heap(), nullptr);
        }
        print_phase(conc);
        print_residue_phase(residue_conc, "conc");
    }
    iris_secure_clear(held, sizeof held);
    reset_request_patterns();
    release_identity();
    iris_esp_keys_close(&keys);
    const Pools end = pools();
    std::printf("IRIS_TLS_DONE alloc=%s result=%s full=%d/%d seq=%d/%d conc=%d/%d internal_free=%zu "
                "internal_largest=%zu\n", IRIS_TLS_LAB_ALLOC,
                full.ok == full.runs && seq.ok == seq.runs && conc.ok == conc.runs && have_template && faults_ok
                    ? "PASS" : "FAIL",
                full.ok, full.runs, seq.ok, seq.runs, conc.ok, conc.runs, end.internal, internal_largest());
}
