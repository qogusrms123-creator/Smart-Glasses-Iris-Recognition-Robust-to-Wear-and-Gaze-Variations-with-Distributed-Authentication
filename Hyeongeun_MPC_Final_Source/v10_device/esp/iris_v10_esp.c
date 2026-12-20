#include "iris_v10_esp.h"

#include <stdio.h>
#include <string.h>

#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

/* I/O workers live on CPU1: the main task (CPU0, priority 1) decodes the JPEG while the warm-up handshakes run, and
   unpinned priority-5 workers preempted it there (board 12-08: decode 0.5 s -> 2.4 s). At idle priority instead the
   handshakes took 4.2-4.5 s and would starve during inference (both cores at priority 5). */
#define WORKER_PRIO 5
#define WORKER_CORE 1
/* Internal RAM (board 12-08, full V10 auth): each worker used at most ~3.6 KB of an 8 KB stack, and the four open
   connections took ~25 KB of the 28 KB left in the main DRAM region, so B4's worker stacks spilled into the 32 KB
   internal reserve. 6 KB stacks and a 1 KB receive buffer give back 12 KB (data arrives in chunks either way). */
#define WORKER_STACK 6144
#define HTTP_RX_BUFFER 1024

static const char *TAG = "iris_v10";

typedef struct {
    int target;
    esp_http_client_handle_t client;
    SemaphoreHandle_t go;
    iris_v10_http *job;
    char url[200];
    int64_t connected_us;          /* when the TCP + TLS connection of the current perform() was up, 0 = reused */
    int timeout_ms;                /* socket timeout of the next perform() */
} worker_t;

static iris_v10_esp_tls T;
static worker_t W[4];
static TaskHandle_t worker_task[4];
/* route[target] = the worker (and keep-alive connection) that carries it. When the coordinator runs on party A's
   node, its ingress also takes /session/start on A's port, so the coordinator needs no connection of its own:
   one TLS handshake less per request (~0.9 s CPU on the glasses, 12-08) and one task stack less.
   Build with IRIS_V10_SEPARATE_COORDINATOR for an ingress that does not route /session/start. */
static int route[4] = {0, 1, 2, 3};

/* "https://host[:port]/..." -> same host (port ignored) */
static int same_host(const char *a, const char *b)
{
    const char *p = strstr(a, "://"), *q = strstr(b, "://");
    if (!p || !q) return 0;
    p += 3, q += 3;
    size_t n = strcspn(p, ":/"), m = strcspn(q, ":/");
    return n == m && n > 0 && strncmp(p, q, n) == 0;
}
static SemaphoreHandle_t done;
static unsigned requests;

static esp_err_t on_event(esp_http_client_event_t *e)
{
    worker_t *w = e->user_data;
    if (e->event_id == HTTP_EVENT_ON_CONNECTED) w->connected_us = esp_timer_get_time();
    if (e->event_id == HTTP_EVENT_ON_DATA && w->job) {
        iris_v10_http *r = w->job;
        size_t room = r->resp_cap - r->resp_len, n = (size_t)e->data_len < room ? (size_t)e->data_len : room;
        memcpy(r->resp + r->resp_len, e->data, n);
        r->resp_len += n;
        if ((size_t)e->data_len > room) r->resp_len = r->resp_cap;   /* overflow: the library rejects it */
    }
    return ESP_OK;
}

static esp_http_client_handle_t open_client(worker_t *w)
{
    esp_http_client_config_t c = {
        .url = T.base_url[w->target],
        .cert_pem = T.server_ca_pem,
        .client_cert_pem = T.client_cert_pem,
        .client_key_pem = T.client_key_pem,
        .keep_alive_enable = true,
        .timeout_ms = 12000,
        .event_handler = on_event,
        .user_data = w,
        .buffer_size = HTTP_RX_BUFFER,
        .buffer_size_tx = 1024,
        .disable_auto_redirect = true,
    };
    return esp_http_client_init(&c);
}

static void perform(worker_t *w, iris_v10_http *r)
{
    for (int attempt = 0; attempt < 2; ++attempt) {      /* second try on a fresh connection (stale keep-alive) */
        if (!w->client && !(w->client = open_client(w))) break;
        esp_http_client_handle_t c = w->client;
        snprintf(w->url, sizeof w->url, "%s%s", T.base_url[w->target], r->path);
        esp_http_client_set_url(c, w->url);
        char auth[80];
        if (r->bearer) {
            snprintf(auth, sizeof auth, "Bearer %s", r->bearer);
            esp_http_client_set_header(c, "Authorization", auth);
        } else {
            esp_http_client_delete_header(c, "Authorization");
        }
        if (r->body) {
            esp_http_client_set_method(c, HTTP_METHOD_POST);
            esp_http_client_set_header(c, "Content-Type", "application/json");
            esp_http_client_set_post_field(c, r->body, (int)r->body_len);
        } else {
            esp_http_client_set_method(c, HTTP_METHOD_GET);
            esp_http_client_delete_header(c, "Content-Type");
            esp_http_client_set_post_field(c, NULL, 0);
        }
        r->resp_len = 0;
        w->job = r;
        w->connected_us = 0;
        esp_http_client_set_timeout_ms(c, w->timeout_ms ? w->timeout_ms : 12000);
        const int64_t start_us = esp_timer_get_time();
        esp_err_t err = esp_http_client_perform(c);
        w->job = NULL;
        requests++;
        if (err == ESP_OK) {
            r->status = esp_http_client_get_status_code(c);
            if (w->connected_us)
                ESP_LOGW(TAG, "target %d %s: new connection in %lld ms", w->target, r->path,
                         (long long)((w->connected_us - start_us) / 1000));
            return;
        }
        int tls_code = 0, tls_flags = 0;
        esp_http_client_get_and_clear_last_tls_error(c, &tls_code, &tls_flags);
        ESP_LOGW(TAG, "target %d %s: %s tls=-0x%04x verify_flags=0x%x after_ms=%lld uptime_ms=%lld", w->target, r->path,
                 esp_err_to_name(err), (unsigned)-tls_code, (unsigned)tls_flags,
                 (long long)((esp_timer_get_time() - start_us) / 1000), (long long)(esp_timer_get_time() / 1000));
        esp_http_client_cleanup(c);
        w->client = NULL;
    }
    r->status = 0;
}

/* the job pointer is handed over in a separate field so on_event only sees it during perform() */
static iris_v10_http *pending[4];

static void worker_entry(void *arg)
{
    worker_t *w = arg;
    for (;;) {
        xSemaphoreTake(w->go, portMAX_DELAY);
        perform(w, pending[w->target]);
        pending[w->target] = NULL;
        xSemaphoreGive(done);
    }
}

static int http(void *ctx, iris_v10_http *reqs, size_t n)
{
    (void)ctx;
    for (size_t i = 0; i < n; ++i) {
        int t = (int)reqs[i].target;
        if (t < 0 || t > 3) return -1;
        int w = route[t];
        if (pending[w]) return -1;                        /* one request per connection per batch */
        pending[w] = &reqs[i];
        xSemaphoreGive(W[w].go);
    }
    for (size_t i = 0; i < n; ++i) xSemaphoreTake(done, portMAX_DELAY);
    return 0;
}

/* Warm-up: open the four keep-alive connections (GET /health) while the caller does something else. */
static iris_v10_http warm_req[4];
static char warm_body[4][64];
static int warm_outstanding;

esp_err_t iris_v10_esp_warm_start(unsigned timeout_ms)
{
    if (!done || warm_outstanding) return ESP_ERR_INVALID_STATE;
    for (int t = 0; t < 4; ++t)
        if (pending[t]) return ESP_ERR_INVALID_STATE;
    warm_outstanding = 0;
    for (int t = 0; t < 4; ++t) {
        memset(&warm_req[t], 0, sizeof warm_req[t]);
        if (route[t] != t) continue;                      /* shares another target's connection */
        warm_req[t].target = (iris_v10_target)t;
        warm_req[t].method = "GET";
        warm_req[t].path = "/health";
        warm_req[t].resp = warm_body[t];
        warm_req[t].resp_cap = sizeof warm_body[t];
        W[t].timeout_ms = (int)timeout_ms;
        pending[t] = &warm_req[t];
        xSemaphoreGive(W[t].go);
        ++warm_outstanding;
    }
    return ESP_OK;
}

int iris_v10_esp_warm_wait(void)
{
    int ok = 0;
    for (; warm_outstanding > 0; --warm_outstanding) xSemaphoreTake(done, portMAX_DELAY);
    for (int t = 0; t < 4; ++t) {
        W[t].timeout_ms = 0;
        if (warm_req[t].status == 200) ++ok;
    }
    return ok;
}

static int rnd(void *ctx, uint8_t *out, size_t n) { (void)ctx; esp_fill_random(out, n); return 0; }
static void slp(void *ctx, unsigned ms) { (void)ctx; vTaskDelay(pdMS_TO_TICKS(ms ? ms : 1)); }
static uint32_t ms_now(void *ctx) { (void)ctx; return (uint32_t)(esp_timer_get_time() / 1000); }

esp_err_t iris_v10_esp_init(const iris_v10_esp_tls *tls)
{
    if (done) return ESP_OK;
    T = *tls;
#ifndef IRIS_V10_SEPARATE_COORDINATOR
    if (same_host(T.base_url[IRIS_V10_GCP], T.base_url[IRIS_V10_A])) route[IRIS_V10_GCP] = IRIS_V10_A;
#endif
    ESP_LOGW(TAG, "coordinator on %s", route[IRIS_V10_GCP] == IRIS_V10_A ? "party A's connection" : "its own connection");
    done = xSemaphoreCreateCounting(4, 0);
    if (!done) return ESP_ERR_NO_MEM;
    for (int t = 0; t < 4; ++t) {
        W[t].target = t;
        if (route[t] != t) continue;
        W[t].go = xSemaphoreCreateBinary();
        if (!W[t].go || xTaskCreatePinnedToCore(worker_entry, "iris_v10_io", WORKER_STACK, &W[t], WORKER_PRIO, &worker_task[t], WORKER_CORE) != pdPASS) return ESP_ERR_NO_MEM;
    }
    return ESP_OK;
}

void iris_v10_esp_bind(iris_v10_config *cfg)
{
    cfg->http = http;
    cfg->random = rnd;
    cfg->sleep = slp;
    cfg->now = NULL;          /* no trusted wall clock on the glasses: ticket lifetime is enforced by the servers */
    cfg->now_ms = ms_now;
    cfg->ctx = NULL;
}

void iris_v10_esp_close(void)
{
    for (int t = 0; t < 4; ++t)
        if (W[t].client) { esp_http_client_cleanup(W[t].client); W[t].client = NULL; }
}

unsigned iris_v10_esp_requests(void) { return requests; }

size_t iris_v10_esp_tasks(TaskHandle_t out[4])
{
    size_t n = 0;
    for (int t = 0; t < 4; ++t) {
        if (route[t] != t) continue;
        if (!worker_task[t]) return 0;
        out[n++] = worker_task[t];
    }
    for (size_t i = n; i < 4; ++i) out[i] = NULL;
    return n;
}
