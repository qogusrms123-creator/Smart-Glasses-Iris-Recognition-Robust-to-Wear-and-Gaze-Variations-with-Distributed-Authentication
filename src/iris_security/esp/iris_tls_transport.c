#include "iris_security_esp.h"
#include <string.h>
#include <strings.h>
#include "esp_heap_caps.h"
#include "esp_http_client.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "lwip/sockets.h"

static const char *identity(const iris_esp_endpoint *ep)
{
    return ep->common_name && ep->common_name[0] ? ep->common_name : ep->hostname;
}

static bool configured(const iris_esp_transport *transport)
{
    if (!transport || !transport->client_cert_pem || !transport->client_cert_pem[0] ||
        !transport->client_key_pem || !transport->client_key_pem[0]) return false;
    for (unsigned i = 0; i < IRIS_SHARE_COUNT; ++i) {
        const iris_esp_endpoint *ep = &transport->endpoint[i];
        if (!ep->hostname || !ep->hostname[0] || !ep->path || ep->path[0] != '/' ||
            !ep->ca_pem || !ep->ca_pem[0]) return false;
        for (unsigned j = 0; j < i; ++j) {
            if (!strcasecmp(identity(ep), identity(&transport->endpoint[j]))) return false;
        }
    }
    return true;
}

// SEND_TIMEOUT_MS caps each network wait. DEADLINE_GUARD_MS is kept back from the
// request's remaining time so that the connection is torn down before the lifetime ends.
enum { SEND_TIMEOUT_MS = 5000, DEADLINE_GUARD_MS = 250 };

// Absolute deadline for one send (iris_esp_send_tls_within). esp_http_client only
// bounds each wait, so a peer that sends one byte at a time keeps the request alive.
// A one-shot esp_timer fires at the deadline and shuts the connected socket down,
// which wakes the blocked read (lwIP LWIP_NETCONN_FULLDUPLEX). The socket is recorded
// by the sending task's own CONNECTED / DISCONNECTED events, under the lock, so the
// timer never touches a closed (possibly reused) descriptor. The sending task waits for
// a fired callback to finish before this struct leaves its stack.
// Not covered: a peer that trickles the TLS handshake itself. The socket is only
// known after the handshake (HTTP_EVENT_ON_CONNECTED); a deadline that passes during
// the handshake shuts the socket at that event. Each handshake wait is still capped.
typedef struct {
    SemaphoreHandle_t lock;
    SemaphoreHandle_t fired;
    StaticSemaphore_t lock_storage;
    StaticSemaphore_t fired_storage;
    int fd;
    bool expired;
} send_deadline;

static void deadline_expired(void *arg)
{
    send_deadline *d = arg;
    xSemaphoreTake(d->lock, portMAX_DELAY);
    d->expired = true;
    if (d->fd >= 0) shutdown(d->fd, SHUT_RDWR);
    xSemaphoreGive(d->lock);
    xSemaphoreGive(d->fired);
}

static esp_err_t on_client_event(esp_http_client_event_t *event)
{
    send_deadline *d = event->user_data;
    if (!d || (event->event_id != HTTP_EVENT_ON_CONNECTED && event->event_id != HTTP_EVENT_DISCONNECTED))
        return ESP_OK;
    xSemaphoreTake(d->lock, portMAX_DELAY);
    d->fd = event->event_id == HTTP_EVENT_ON_CONNECTED ? esp_http_client_get_socket(event->client) : -1;
    if (d->expired && d->fd >= 0) shutdown(d->fd, SHUT_RDWR);   // the deadline passed during the handshake
    xSemaphoreGive(d->lock);
    return ESP_OK;
}

static int send_tls(void *context, const iris_request *request, unsigned recipient,
                    const uint8_t share[IRIS_TEMPLATE_BYTES], int timeout_ms, uint64_t deadline_ms)
{
    const iris_esp_transport *transport = context;
    if (!request || !share || recipient >= IRIS_SHARE_COUNT || !configured(transport)) return -1;
    const iris_esp_endpoint *ep = &transport->endpoint[recipient];
    send_deadline deadline = {.fd = -1};
    esp_timer_handle_t timer = NULL;
    if (deadline_ms) {
        deadline.lock = xSemaphoreCreateMutexStatic(&deadline.lock_storage);
        deadline.fired = xSemaphoreCreateBinaryStatic(&deadline.fired_storage);
        const esp_timer_create_args_t timer_args = {
            .callback = deadline_expired, .arg = &deadline, .dispatch_method = ESP_TIMER_TASK, .name = "iris_send",
        };
        if (esp_timer_create(&timer_args, &timer) != ESP_OK) return -1;
    }
    const esp_http_client_config_t settings = {
        .host = ep->hostname,
        .path = ep->path,
        .port = ep->port ? ep->port : 443,
        .method = HTTP_METHOD_POST,
        .transport_type = HTTP_TRANSPORT_OVER_SSL,
        .cert_pem = ep->ca_pem,
        .common_name = ep->common_name,
        .client_cert_pem = transport->client_cert_pem,
        .client_key_pem = transport->client_key_pem,
        .disable_auto_redirect = true,
        .timeout_ms = timeout_ms,
        .event_handler = timer ? on_client_event : NULL,
        .user_data = timer ? &deadline : NULL,
    };
    esp_http_client_handle_t client = esp_http_client_init(&settings);
    if (!client) {
        if (timer) esp_timer_delete(timer);
        return -1;
    }

    // Wire v1: version, operation, recipient, key version (BE), nonce, scope, share.
    uint8_t packet[7 + IRIS_NONCE_BYTES + IRIS_SCOPE_BYTES + IRIS_TEMPLATE_BYTES] = {
        1, (uint8_t)request->operation, (uint8_t)recipient,
    };
    for (unsigned i = 0; i < 4; ++i) packet[3 + i] = (uint8_t)(request->key_version >> (24 - 8 * i));
    memcpy(packet + 7, request->nonce, IRIS_NONCE_BYTES);
    memcpy(packet + 7 + IRIS_NONCE_BYTES, request->scope, IRIS_SCOPE_BYTES);
    memcpy(packet + sizeof packet - IRIS_TEMPLATE_BYTES, share, IRIS_TEMPLATE_BYTES);

    esp_err_t status = esp_http_client_set_header(client, "Content-Type", "application/octet-stream");
    if (status == ESP_OK) status = esp_http_client_set_post_field(client, (const char *)packet, sizeof packet);
    bool armed = false;
    if (status == ESP_OK && timer) {
        status = esp_timer_start_once(timer, deadline_ms * 1000);
        armed = status == ESP_OK;
    }
    if (status == ESP_OK) status = esp_http_client_perform(client);
    if (timer) {
        // An armed timer that can no longer be stopped has fired: wait until its
        // callback is done with `deadline`.
        if (armed && esp_timer_stop(timer) != ESP_OK) xSemaphoreTake(deadline.fired, portMAX_DELAY);
        esp_timer_delete(timer);
    }
    const int result = status == ESP_OK && !deadline.expired ? esp_http_client_get_status_code(client) : 0;
    esp_http_client_cleanup(client);
    iris_secure_clear(packet, sizeof packet);
    return result >= 200 && result < 300 ? 0 : -1;
}

int iris_esp_send_tls(void *context, const iris_request *request, unsigned recipient,
                      const uint8_t share[IRIS_TEMPLATE_BYTES])
{
    return send_tls(context, request, recipient, share, SEND_TIMEOUT_MS, 0);
}

int iris_esp_send_tls_within(void *context, const iris_request *request, unsigned recipient,
                             const uint8_t share[IRIS_TEMPLATE_BYTES], uint64_t remaining_ms)
{
    if (remaining_ms <= DEADLINE_GUARD_MS) return -1;   // too little time left to finish a send
    const uint64_t deadline = remaining_ms - DEADLINE_GUARD_MS;
    const int timeout = deadline < SEND_TIMEOUT_MS ? (int)deadline : SEND_TIMEOUT_MS;
    return send_tls(context, request, recipient, share, timeout, deadline);
}

// ---------- provisioned delivery settings ----------
static esp_err_t read_text(const iris_esp_keys *keys, const char *name, char *out, size_t capacity)
{
    size_t bytes = capacity - 1;   // keep a terminating NUL even if the entry lacks one
    const esp_err_t status = iris_esp_secret_read(keys, name, out, &bytes);
    if (status != ESP_OK) return status;
    out[bytes] = '\0';
    return bytes > 1 && strlen(out) == bytes - 1 ? ESP_OK : ESP_ERR_INVALID_SIZE;   // one NUL, at the end
}

esp_err_t iris_esp_delivery_open(iris_esp_delivery *d, const iris_esp_keys *keys)
{
    if (!d || !keys) return ESP_ERR_INVALID_ARG;
    memset(d, 0, sizeof *d);
    d->pem = heap_caps_calloc(3, IRIS_ESP_PEM_CAPACITY, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (!d->pem) return ESP_ERR_NO_MEM;
    char *cert = d->pem, *key = cert + IRIS_ESP_PEM_CAPACITY, *ca = key + IRIS_ESP_PEM_CAPACITY;
    esp_err_t status = read_text(keys, "tls_cert", cert, IRIS_ESP_PEM_CAPACITY);
    if (status == ESP_OK) status = read_text(keys, "tls_key", key, IRIS_ESP_PEM_CAPACITY);
    if (status == ESP_OK) status = read_text(keys, "tls_ca", ca, IRIS_ESP_PEM_CAPACITY);
    for (unsigned i = 0; status == ESP_OK && i < IRIS_SHARE_COUNT; ++i) {
        char name[5] = {'m', 'p', 'c', (char)('0' + i), '\0'};
        const char *host = NULL, *common_name = NULL;
        uint16_t port = 0;
        status = read_text(keys, name, d->endpoint_text[i], IRIS_ESP_ENDPOINT_TEXT);
        if (status == ESP_OK && iris_parse_endpoint(d->endpoint_text[i], &host, &port, &common_name) != 0)
            status = ESP_ERR_INVALID_ARG;
        if (status == ESP_OK) d->transport.endpoint[i] = (iris_esp_endpoint){host, "/share", ca, port, common_name};
    }
    d->transport.client_cert_pem = cert;
    d->transport.client_key_pem = key;
    if (status == ESP_OK && !configured(&d->transport)) status = ESP_ERR_INVALID_ARG;
    if (status != ESP_OK) iris_esp_delivery_close(d);
    return status;
}

void iris_esp_delivery_close(iris_esp_delivery *d)
{
    if (!d) return;
    if (d->pem) iris_secure_clear(d->pem, 3 * IRIS_ESP_PEM_CAPACITY);
    heap_caps_free(d->pem);
    iris_secure_clear(d, sizeof *d);
}

// ---------- one request inside the secure TLS pool ----------
iris_sec_status iris_esp_authenticate_pooled(iris_request_gate *gate, const iris_request *request,
                                             const iris_auth_ops *ops, iris_auth_workspace *workspace,
                                             iris_tls_pool_stats *stats, bool *pool_clean,
                                             iris_tls_pool_inspect_fn inspect, void *inspect_context)
{
    iris_tls_pool_stats s = {0};
    bool clean = true;
    iris_sec_status status;
    if (iris_tls_pool_capacity() == 0) {
        status = iris_authenticate(gate, request, ops, workspace);
    } else {
        const TaskHandle_t self = xTaskGetCurrentTaskHandle();
        if (iris_tls_pool_begin(&self, 1) != ESP_OK) {
            status = IRIS_SEC_TRANSPORT;
        } else {
            status = iris_authenticate(gate, request, ops, workspace);
            clean = iris_tls_pool_end_inspect(&s, inspect, inspect_context) == ESP_OK && s.residue == 0;
        }
    }
    if (stats) *stats = s;
    if (pool_clean) *pool_clean = clean;
    return status;
}
