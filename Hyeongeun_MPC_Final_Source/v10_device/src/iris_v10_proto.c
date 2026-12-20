/* V10 wire protocol v4 on the device (mirror of iris-secure-v10 glass_client.py, fail closed).
 *
 * Every server answer is canonical JSON (sort_keys, no spaces), so the raw "body" text inside a reply is exactly
 * the byte string the server signed. Signatures are therefore checked over raw spans; nothing is re-serialised.
 * Not re-entrant: one authentication at a time (a static workspace, ~32 KB, holds request and reply buffers).
 */
#include "iris_v10_internal.h"
#include "monocypher-ed25519.h"

#include <stdio.h>
#include <string.h>

#ifdef ESP_PLATFORM
#include "esp_attr.h"
#endif
#ifndef IRIS_V10_WORK_ATTR
#define IRIS_V10_WORK_ATTR            /* firmware may place the workspace, e.g. in internal RAM only */
#endif

enum { RESP_CAP = 4096, REQ_CAP = 5120, TICKET_CAP = 1024, REC_CAP = 1200, MSG_CAP = 768, BUSY_SESSIONS = 3 };

static const char ROLE[3] = {'A', 'B', 'C'};

typedef struct {
    char resp[3][RESP_CAP];
    char req[3][REQ_CAP];
    char ticket[TICKET_CAP];
    size_t ticket_len;
    char rec[3][REC_CAP];             /* PREPARED (auth, enroll stage) or STAGED (enroll activate) receipts */
    size_t rec_len[3];
    char msg[MSG_CAP];
    size_t msg_len;
    char msg_hash[65];
    char session[33];
    char nonce[3][65];
    char pair_hash[3][65];
    uint8_t sig[64];
    char sig_b64[89];
    char token[3][65];
    uint64_t share[3][IRIS_V10_DIM];  /* a, b, c: secret until the pairs are sent */
    uint8_t raw[2 * IRIS_V10_DIM * 8];
    int busy;
} work_t;

static IRIS_V10_WORK_ATTR work_t W;

typedef struct {
    const iris_v10_config *cfg;
    iris_v10_result *out;
    uint32_t t0;
} run_t;

/* ---------------------------------------------------------------- small helpers */
static uint32_t ms(const run_t *R) { return R->cfg->now_ms ? R->cfg->now_ms(R->cfg->ctx) : 0; }
static uint32_t elapsed(const run_t *R) { return ms(R) - R->t0; }

static int is_hex(const char *s, size_t n)
{
    if (strlen(s) != n) return 0;
    for (size_t i = 0; i < n; ++i)
        if (!((s[i] >= '0' && s[i] <= '9') || (s[i] >= 'a' && s[i] <= 'f'))) return 0;
    return 1;
}

static int device_ok(const char *d)
{
    size_t n = strlen(d);
    if (n < 1 || n > 48) return 0;
    for (size_t i = 0; i < n; ++i) {
        char c = d[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-')) return 0;
    }
    return 1;
}

static void set_error(run_t *R, const char *who, const char *path, const char *detail)
{
    if (R->out->error[0]) return;
    snprintf(R->out->error, sizeof R->out->error, "%s:%s:%s", who, path, detail);
}

/* error detail of a failed exchange: server {"error":...}, else http_<code> / transport */
static void http_error(run_t *R, char role, const char *path, const iris_v10_http *h)
{
    char who[2] = {role, 0}, detail[64];
    if (h->status == 0) snprintf(detail, sizeof detail, "transport");
    else if (h->resp_len >= h->resp_cap) snprintf(detail, sizeof detail, "reply_too_large");
    else if (iris_v10_json_str(h->resp, h->resp_len, "error", detail, sizeof detail))
        snprintf(detail, sizeof detail, "http_%d", h->status);
    set_error(R, who, path, detail);
}

static int ok_status(const iris_v10_http *h) { return h->status >= 200 && h->status < 300 && h->resp_len < h->resp_cap; }

static void prep(iris_v10_http *h, iris_v10_target t, const char *method, const char *path, const char *body,
                 size_t len, const char *bearer, char *resp)
{
    h->target = t; h->method = method; h->path = path; h->body = body; h->body_len = len; h->bearer = bearer;
    h->resp = resp; h->resp_cap = RESP_CAP; h->resp_len = 0; h->status = 0;
}

static int exchange(run_t *R, iris_v10_http *h, size_t n)
{
    return R->cfg->http(R->cfg->ctx, h, n) ? -1 : 0;   /* per-exchange status 0 marks a transport failure */
}

static void sleep_ms(const run_t *R, unsigned t) { if (R->cfg->sleep) R->cfg->sleep(R->cfg->ctx, t); }

/* ---------------------------------------------------------------- signatures */
void iris_v10_public_key(const uint8_t seed[32], uint8_t pub[32])
{
    uint8_t s[32], sk[64];
    memcpy(s, seed, 32);
    crypto_ed25519_key_pair(sk, pub, s);
    iris_v10_secure_zero(sk, sizeof sk);
    iris_v10_secure_zero(s, sizeof s);
}

static void sign(const uint8_t seed[32], const char *m, size_t n, uint8_t sig[64])
{
    uint8_t s[32], sk[64], pub[32];
    memcpy(s, seed, 32);
    crypto_ed25519_key_pair(sk, pub, s);
    crypto_ed25519_sign(sig, sk, (const uint8_t *)m, n);
    iris_v10_secure_zero(sk, sizeof sk);
    iris_v10_secure_zero(s, sizeof s);
}

int iris_v10_verify_envelope(const char *env, size_t len, const uint8_t pub[32], const char **body, size_t *body_len)
{
    iris_v10_span b, s;
    uint8_t sig[64 + 3];
    if (iris_v10_json_count(env, len) != 2) return -1;
    if (iris_v10_json_get(env, len, "body", &b) || b.n < 2 || b.p[0] != '{') return -1;
    if (iris_v10_json_get(env, len, "sig", &s) || s.n < 2 || s.p[0] != '"') return -1;
    if (iris_v10_json_count(b.p, b.n) < 0) return -1;
    if (iris_v10_b64_decode(s.p + 1, s.n - 2, sig, sizeof sig) != 64) return -1;
    if (crypto_ed25519_check(sig, pub, (const uint8_t *)b.p, b.n) != 0) return -1;
    *body = b.p;
    *body_len = b.n;
    return 0;
}

static int body_str_is(const char *b, size_t n, const char *key, const char *want)
{
    char v[80];
    return iris_v10_json_str(b, n, key, v, sizeof v) == 0 && strcmp(v, want) == 0;
}

static int body_int_is(const char *b, size_t n, const char *key, int64_t want)
{
    int64_t v;
    return iris_v10_json_int(b, n, key, &v) == 0 && v == want;
}

/* party receipt as glass_client.verify_party_receipt; on success copies env into dst (if given) */
static int check_receipt(run_t *R, int r, const char *env, size_t len, const char *operation, const char *status,
                         char *dst, size_t *dst_len)
{
    const char *b;
    size_t n;
    char role[2] = {ROLE[r], 0};
    if (iris_v10_verify_envelope(env, len, R->cfg->party_pub[r], &b, &n)) return -1;
    if (!body_int_is(b, n, "v", 4) || !body_str_is(b, n, "purpose", "iris-party-receipt") ||
        !body_str_is(b, n, "role", role) || !body_str_is(b, n, "session", W.session) ||
        !body_str_is(b, n, "operation", operation) || !body_str_is(b, n, "status", status) ||
        !body_str_is(b, n, "message_hash", W.msg_hash))
        return -1;
    if (dst) {
        if (len >= REC_CAP) return -1;
        memcpy(dst, env, len);
        dst[len] = 0;
        *dst_len = len;
    }
    return 0;
}

/* {"receipt": <env>} in h->resp */
static int reply_receipt(run_t *R, int r, const iris_v10_http *h, const char *path, const char *operation,
                         const char *status, char *dst, size_t *dst_len)
{
    iris_v10_span e;
    char who[2] = {ROLE[r], 0}, detail[40];
    if (!ok_status(h)) { http_error(R, ROLE[r], path, h); return -1; }
    if (iris_v10_json_get(h->resp, h->resp_len, "receipt", &e) ||
        check_receipt(R, r, e.p, e.n, operation, status, dst, dst_len)) {
        snprintf(detail, sizeof detail, "invalid_%s_receipt", status);
        set_error(R, who, path, detail);
        return -1;
    }
    return 0;
}

/* {"receipts":{"A":..,"B":..,"C":..},"session":".."} from W.rec */
static size_t receipts_body(char *dst, size_t cap)
{
    size_t need = 40 + W.rec_len[0] + W.rec_len[1] + W.rec_len[2] + 32 + 16;
    if (need >= cap) return 0;
    int n = snprintf(dst, cap, "{\"receipts\":{\"A\":%s,\"B\":%s,\"C\":%s},\"session\":\"%s\"}", W.rec[0], W.rec[1],
                     W.rec[2], W.session);
    return n > 0 && (size_t)n < cap ? (size_t)n : 0;
}

/* POST the receipts body to roles in mask; results in h[r] */
static void post_receipts(run_t *R, const char *path, unsigned mask, iris_v10_http h[3])
{
    static IRIS_V10_WORK_ATTR char body[REQ_CAP];
    size_t len = receipts_body(body, sizeof body);
    iris_v10_http q[3];
    int idx[3], k = 0;
    for (int r = 0; r < 3; ++r) {
        prep(&h[r], (iris_v10_target)(IRIS_V10_A + r), "POST", path, body, len, NULL, W.resp[r]);
        if ((mask >> r) & 1) { q[k] = h[r]; idx[k++] = r; }
    }
    if (!len || !k) return;
    exchange(R, q, (size_t)k);
    for (int i = 0; i < k; ++i) h[idx[i]] = q[i];
}

static void cancel_all(run_t *R)
{
    iris_v10_http h[3];
    post_receipts(R, "/auth/cancel", 7, h);
}

/* ---------------------------------------------------------------- ticket, nonces, prepare */
static int check_ticket(run_t *R, const char *operation)
{
    const char *b;
    size_t n;
    char v[80];
    int64_t issued, expires;
    if (iris_v10_verify_envelope(W.ticket, W.ticket_len, R->cfg->gcp_pub, &b, &n) || iris_v10_json_count(b, n) != 9 ||
        !body_int_is(b, n, "v", 4) || !body_str_is(b, n, "purpose", "iris-session-v4") ||
        !body_str_is(b, n, "device", R->cfg->device) || !body_int_is(b, n, "version", R->cfg->version) ||
        !body_str_is(b, n, "operation", operation) ||
        iris_v10_json_str(b, n, "gcp_nonce", v, sizeof v) || !is_hex(v, 64) ||
        iris_v10_json_str(b, n, "session", W.session, sizeof W.session) || !is_hex(W.session, 32) ||
        iris_v10_json_int(b, n, "issued", &issued) || iris_v10_json_int(b, n, "expires", &expires) ||
        !(expires - issued > 0 && expires - issued <= 120))
        return -1;
    if (R->cfg->now) {
        int64_t now = R->cfg->now(R->cfg->ctx);
        if (now > 0 && (issued > now + 5 || expires <= now)) return -2;
    }
    return 0;
}

static size_t build_msg(const run_t *R, const char *operation)
{
    uint8_t th[32];
    char th_hex[65];
    iris_v10_sha256((const uint8_t *)W.ticket, W.ticket_len, th);
    iris_v10_hex(th, 32, th_hex);
    int n = snprintf(W.msg, sizeof W.msg,
                     "{\"device\":\"%s\",\"nonces\":{\"A\":\"%s\",\"B\":\"%s\",\"C\":\"%s\"},\"operation\":\"%s\","
                     "\"pair_hashes\":{\"A\":\"%s\",\"B\":\"%s\",\"C\":\"%s\"},\"purpose\":\"iris-device-request-v4\","
                     "\"session\":\"%s\",\"ticket_hash\":\"%s\",\"v\":4,\"version\":%d}",
                     R->cfg->device, W.nonce[0], W.nonce[1], W.nonce[2], operation, W.pair_hash[0], W.pair_hash[1],
                     W.pair_hash[2], W.session, th_hex, R->cfg->version);
    return n > 0 && (size_t)n < sizeof W.msg ? (size_t)n : 0;
}

/* replicated pair of role r: A=[a,b], B=[b,c], C=[c,a], little-endian u64 */
static void pair_raw(int r)
{
    const uint64_t *x = W.share[r], *y = W.share[(r + 1) % 3];
    for (int i = 0; i < IRIS_V10_DIM; ++i)
        for (int k = 0; k < 8; ++k) {
            W.raw[8 * i + k] = (uint8_t)(x[i] >> (8 * k));
            W.raw[8 * (IRIS_V10_DIM + i) + k] = (uint8_t)(y[i] >> (8 * k));
        }
}

static int start_and_prepare(run_t *R, const int16_t q[IRIS_V10_DIM], const char *operation)
{
    const iris_v10_config *c = R->cfg;
    iris_v10_http h[3];
    iris_v10_span s;
    char path[24];
    int rc = -1;

    /* 1. ticket from the coordinator */
    int bl = snprintf(W.req[0], REQ_CAP, "{\"device\":\"%s\",\"operation\":\"%s\",\"version\":%d}", c->device,
                      operation, c->version);
    for (int t = 0; t < 2; ++t) {   /* no state exists yet: one retry after a transport failure is safe */
        prep(&h[0], IRIS_V10_GCP, "POST", "/session/start", W.req[0], (size_t)bl, NULL, W.resp[0]);
        exchange(R, h, 1);
        if (h[0].status) break;
        sleep_ms(R, 300);
    }
    if (!ok_status(&h[0])) { http_error(R, 'G', "/session/start", &h[0]); return -1; }
    if (iris_v10_json_get(h[0].resp, h[0].resp_len, "ticket", &s) || s.n >= TICKET_CAP) {
        set_error(R, "GCP", "/session/start", "no_ticket");
        return -1;
    }
    memcpy(W.ticket, s.p, s.n);
    W.ticket[s.n] = 0;
    W.ticket_len = s.n;
    int tr = check_ticket(R, operation);
    if (tr) { set_error(R, "GCP", "/session/start", tr == -2 ? "ticket_time" : "bad_ticket"); return -1; }
    memcpy(R->out->session, W.session, sizeof W.session);
    R->out->ms_ticket = elapsed(R);

    /* 2. one fresh nonce per node (parallel) */
    bl = snprintf(W.req[0], REQ_CAP, "{\"ticket\":%s}", W.ticket);
    for (int r = 0; r < 3; ++r)
        prep(&h[r], (iris_v10_target)(IRIS_V10_A + r), "POST", "/nonce", W.req[0], (size_t)bl, NULL, W.resp[r]);
    exchange(R, h, 3);
    for (int r = 0; r < 3; ++r) {
        char role[2] = {ROLE[r], 0}, who[2] = {ROLE[r], 0};
        if (!ok_status(&h[r])) { http_error(R, ROLE[r], "/nonce", &h[r]); return -1; }
        if (!body_str_is(h[r].resp, h[r].resp_len, "role", role) ||
            !body_str_is(h[r].resp, h[r].resp_len, "session", W.session) ||
            iris_v10_json_str(h[r].resp, h[r].resp_len, "nonce", W.nonce[r], sizeof W.nonce[r]) ||
            !is_hex(W.nonce[r], 64)) {
            set_error(R, who, "/nonce", "invalid_challenge");
            return -1;
        }
    }
    R->out->ms_nonce = elapsed(R);

    /* 3. shares: a, b uniform; c = q - a - b (mod 2^64) */
    if (c->random(c->ctx, (uint8_t *)W.share[0], sizeof W.share[0]) ||
        c->random(c->ctx, (uint8_t *)W.share[1], sizeof W.share[1])) {
        set_error(R, "dev", "random", "rng_failed");
        goto wipe;
    }
    for (int i = 0; i < IRIS_V10_DIM; ++i) {
        if (q[i] < -IRIS_V10_SCALE || q[i] > IRIS_V10_SCALE) { set_error(R, "dev", "q10", "out_of_range"); goto wipe; }
        W.share[2][i] = (uint64_t)(int64_t)q[i] - W.share[0][i] - W.share[1][i];
    }
    for (int r = 0; r < 3; ++r) {
        uint8_t d[32];
        pair_raw(r);
        iris_v10_sha256(W.raw, sizeof W.raw, d);
        iris_v10_hex(d, 32, W.pair_hash[r]);
    }

    /* 4. one device signature over the canonical request */
    W.msg_len = build_msg(R, operation);
    if (!W.msg_len) { set_error(R, "dev", "msg", "too_long"); goto wipe; }
    {
        uint8_t d[32];
        iris_v10_sha256((const uint8_t *)W.msg, W.msg_len, d);
        iris_v10_hex(d, 32, W.msg_hash);
    }
    sign(c->device_seed, W.msg, W.msg_len, W.sig);
    iris_v10_b64_encode(W.sig, 64, W.sig_b64);

    /* 5. prepare on A, B, C (parallel), each with its own pair */
    snprintf(path, sizeof path, "/%s/prepare", operation);
    for (int r = 0; r < 3; ++r) {
        char *p = W.req[r];
        size_t need = 60 + sizeof W.sig_b64 + W.msg_len + (sizeof W.raw + 2) / 3 * 4 + W.ticket_len;
        if (need >= REQ_CAP) { set_error(R, "dev", "prepare", "too_long"); goto wipe; }
        int n = snprintf(p, REQ_CAP, "{\"device_signature\":\"%s\",\"message\":%s,\"pair\":\"", W.sig_b64, W.msg);
        pair_raw(r);
        n += (int)iris_v10_b64_encode(W.raw, sizeof W.raw, p + n);
        n += snprintf(p + n, REQ_CAP - (size_t)n, "\",\"ticket\":%s}", W.ticket);
        prep(&h[r], (iris_v10_target)(IRIS_V10_A + r), "POST", path, p, (size_t)n, NULL, W.resp[r]);
    }
    iris_v10_secure_zero(W.share, sizeof W.share);
    iris_v10_secure_zero(W.raw, sizeof W.raw);
    exchange(R, h, 3);
    for (int r = 0; r < 3; ++r) iris_v10_secure_zero(W.req[r], REQ_CAP);   /* the bodies held the pairs */
    for (int r = 0; r < 3; ++r)
        if (reply_receipt(R, r, &h[r], path, operation, "PREPARED", W.rec[r], &W.rec_len[r])) return -1;
    R->out->ms_prepare = elapsed(R);
    return 0;
wipe:
    iris_v10_secure_zero(W.share, sizeof W.share);
    iris_v10_secure_zero(W.raw, sizeof W.raw);
    return rc;
}

/* ---------------------------------------------------------------- auth */
/* 0 = all three RESERVED, 1 = still busy at the deadline, -1 = error */
static int reserve_all(run_t *R)
{
    const iris_v10_config *c = R->cfg;
    unsigned wait = c->reserve_wait_ms > 90000 ? 90000 : c->reserve_wait_ms;
    uint32_t start = ms(R);
    for (unsigned attempt = 0;; ++attempt) {
        iris_v10_http h[3];
        unsigned held = 0;
        int busy = 0;
        char saved_error[sizeof R->out->error];
        memcpy(saved_error, R->out->error, sizeof saved_error);
        post_receipts(R, "/auth/reserve", 7, h);
        for (int r = 0; r < 3; ++r) {
            char detail[64] = "";
            if (h[r].resp_len < h[r].resp_cap)
                iris_v10_json_str(h[r].resp, h[r].resp_len, "error", detail, sizeof detail);
            if (strstr(detail, "mpc_busy")) busy = 1;
            if (reply_receipt(R, r, &h[r], "/auth/reserve", "auth", "RESERVED", NULL, NULL) == 0) held |= 1u << r;
        }
        if (held == 7) { memcpy(R->out->error, saved_error, sizeof saved_error); return 0; }
        if (held) { iris_v10_http rel[3]; post_receipts(R, "/auth/release", held, rel); }
        uint32_t spent = ms(R) - start;
        if (!c->now_ms || spent >= wait) return busy ? 1 : -1;
        if (!busy) return -1;
        memcpy(R->out->error, saved_error, sizeof saved_error);   /* busy is not an error yet */
        uint8_t j = 0;
        c->random(c->ctx, &j, 1);
        unsigned back = 200 + 200 * (attempt + 1);
        sleep_ms(R, (back > 1500 ? 1500 : back) + j % 100);
    }
}

static int check_final(run_t *R, int r, const char *env, size_t len, const char *status, char decision[16])
{
    const char *b;
    size_t n;
    char role[2] = {ROLE[r], 0};
    if (iris_v10_verify_envelope(env, len, R->cfg->party_pub[r], &b, &n)) return -1;
    if (!body_int_is(b, n, "v", 4) || !body_str_is(b, n, "purpose", "iris-party-receipt") ||
        !body_str_is(b, n, "role", role) || !body_str_is(b, n, "session", W.session) ||
        !body_str_is(b, n, "device", R->cfg->device) || !body_int_is(b, n, "version", R->cfg->version) ||
        !body_str_is(b, n, "operation", "auth") || !body_str_is(b, n, "message_hash", W.msg_hash) ||
        !body_str_is(b, n, "program", "iris_final") ||
        !body_str_is(b, n, "source_sha256", R->cfg->mpc_source_sha256) || !body_str_is(b, n, "status", status))
        return -1;
    decision[0] = 0;
    iris_v10_json_str(b, n, "decision", decision, 16);   /* null for non-COMPLETE */
    return 0;
}

static iris_v10_decision collect(run_t *R)
{
    const iris_v10_config *c = R->cfg;
    iris_v10_http h[3];
    char status[3][16] = {"", "", ""}, decision[3][16] = {"", "", ""};
    unsigned done = 0;
    char path[48];

    for (int r = 0; r < 3; ++r) {   /* bearer = possession of the device signature, bound to role + session */
        iris_v10_sha256_ctx s;
        uint8_t d[32];
        char role = ROLE[r];
        iris_v10_sha256_init(&s);
        iris_v10_sha256_update(&s, (const uint8_t *)"iris-status-v6\0", 15);
        iris_v10_sha256_update(&s, (const uint8_t *)&role, 1);
        iris_v10_sha256_update(&s, (const uint8_t *)W.session, 32);
        iris_v10_sha256_update(&s, W.sig, 64);
        iris_v10_sha256_final(&s, d);
        iris_v10_hex(d, 32, W.token[r]);
    }

    post_receipts(R, "/auth/run", 7, h);
    for (int r = 0; r < 3; ++r) {
        char who[2] = {ROLE[r], 0};
        if (!ok_status(&h[r])) { http_error(R, ROLE[r], "/auth/run", &h[r]); cancel_all(R); return IRIS_V10_ABORT; }
        if (!body_str_is(h[r].resp, h[r].resp_len, "status", "RUNNING")) {
            set_error(R, who, "/auth/run", "run_rejected");
            cancel_all(R);
            return IRIS_V10_ABORT;
        }
    }
    R->out->ms_run = elapsed(R);

    snprintf(path, sizeof path, "/status/%s", W.session);
    uint32_t start = ms(R);
    for (;;) {
        iris_v10_http q[3];
        int idx[3], k = 0;
        for (int r = 0; r < 3; ++r)
            if (!((done >> r) & 1)) {
                prep(&q[k], (iris_v10_target)(IRIS_V10_A + r), "GET", path, NULL, 0, W.token[r], W.resp[r]);
                idx[k++] = r;
            }
        exchange(R, q, (size_t)k);
        R->out->status_polls++;
        for (int i = 0; i < k; ++i) {
            int r = idx[i];
            char st[16], who[2] = {ROLE[r], 0};
            iris_v10_span e;
            if (!ok_status(&q[i]) || iris_v10_json_str(q[i].resp, q[i].resp_len, "status", st, sizeof st)) continue;
            if (strcmp(st, "COMPLETE") && strcmp(st, "ERROR") && strcmp(st, "ABORT")) continue;
            if (iris_v10_json_get(q[i].resp, q[i].resp_len, "receipt", &e) || e.n < 2 || e.p[0] != '{') {
                set_error(R, who, "/status", "unsigned_terminal_result");
                return IRIS_V10_ABORT;
            }
            if (check_final(R, r, e.p, e.n, st, decision[r])) {
                set_error(R, who, "/status", "invalid_signed_result");
                return IRIS_V10_ABORT;
            }
            memcpy(status[r], st, sizeof st);
            done |= 1u << r;
        }
        int failed = 0;
        for (int r = 0; r < 3; ++r)
            if (((done >> r) & 1) && strcmp(status[r], "COMPLETE")) failed = 1;
        if (done == 7 || failed) break;
        if (c->now_ms && ms(R) - start >= c->timeout_ms) break;
        if (!c->now_ms && R->out->status_polls * (c->poll_ms ? c->poll_ms : 1) >= c->timeout_ms) break;
        sleep_ms(R, c->poll_ms);
    }
    R->out->ms_result = elapsed(R);

    /* 3-of-3: A, B and C all signed the same COMPLETE decision */
    for (int r = 0; r < 3; ++r)
        if ((done >> r) & 1 && strcmp(status[r], "COMPLETE")) {
            char who[2] = {ROLE[r], 0};
            set_error(R, who, "/status", status[r]);
            return IRIS_V10_ABORT;
        }
    if (done != 7) { set_error(R, "dev", "/status", "timeout"); cancel_all(R); return IRIS_V10_ABORT; }
    if (!strcmp(decision[0], "ACCEPT") && !strcmp(decision[1], "ACCEPT") && !strcmp(decision[2], "ACCEPT"))
        return IRIS_V10_ACCEPT;
    if (!strcmp(decision[0], "DENY") && !strcmp(decision[1], "DENY") && !strcmp(decision[2], "DENY"))
        return IRIS_V10_DENY;
    set_error(R, "dev", "/status", "decision_mismatch");
    return IRIS_V10_ABORT;
}

static int config_ok(const iris_v10_config *c) { return c && c->http && c->random && device_ok(c->device) && c->version > 0; }

static int begin(run_t *R, const iris_v10_config *cfg, iris_v10_result *out)
{
    memset(out, 0, sizeof *out);
    out->decision = IRIS_V10_ABORT;
    R->cfg = cfg; R->out = out; R->t0 = 0;
    if (!config_ok(cfg)) { snprintf(out->error, sizeof out->error, "dev:config:invalid"); return -1; }
    if (cfg->mpc_source_sha256[64] != 0 || !is_hex(cfg->mpc_source_sha256, 64)) {
        snprintf(out->error, sizeof out->error, "dev:config:mpc_hash");
        return -1;
    }
    if (W.busy) { snprintf(out->error, sizeof out->error, "dev:busy:reentered"); return -1; }
    W.busy = 1;
    R->t0 = ms(R);
    return 0;
}

static void end(void)
{
    iris_v10_secure_zero(&W, sizeof W);   /* also clears busy */
}

iris_v10_decision iris_v10_auth(const iris_v10_config *cfg, const int16_t q[IRIS_V10_DIM], iris_v10_result *out)
{
    run_t R;
    if (begin(&R, cfg, out)) return IRIS_V10_ABORT;
    iris_v10_decision d = IRIS_V10_ABORT;
    for (int attempt = 1; attempt <= BUSY_SESSIONS; ++attempt) {   /* fresh session every attempt */
        if (start_and_prepare(&R, q, "auth")) break;
        int rv = reserve_all(&R);
        R.out->ms_reserve = elapsed(&R);
        if (rv == 0) { d = collect(&R); break; }
        cancel_all(&R);
        if (rv < 0 || attempt == BUSY_SESSIONS) { set_error(&R, "dev", "/auth/reserve", rv > 0 ? "mpc_busy" : "error"); break; }
        uint8_t j = 0;
        cfg->random(cfg->ctx, &j, 1);
        sleep_ms(&R, (3000u << (attempt - 1)) / 2 + (unsigned)j * 12);   /* 1.5-4.5 s, then 3-6 s */
    }
    out->decision = d;
    end();
    return d;
}

/* ---------------------------------------------------------------- enroll (stage -> activate, 3-of-3) */
static unsigned enroll_step(run_t *R, const char *step, const char *want)
{
    static IRIS_V10_WORK_ATTR char next[3][REC_CAP];     /* new receipts; they replace W.rec only once all three are in */
    size_t next_len[3] = {0, 0, 0};
    char path[24];
    unsigned ok = 0;
    snprintf(path, sizeof path, "/enroll/%s", step);
    for (int attempt = 0; attempt < 3 && ok != 7; ++attempt) {
        iris_v10_http h[3];
        if (attempt) sleep_ms(R, attempt == 1 ? 3000 : 6000);
        post_receipts(R, path, 7u & ~ok, h);
        for (int r = 0; r < 3; ++r)
            if (!((ok >> r) & 1) && reply_receipt(R, r, &h[r], path, "enroll", want, next[r], &next_len[r]) == 0)
                ok |= 1u << r;
    }
    if (ok == 7)
        for (int r = 0; r < 3; ++r) { memcpy(W.rec[r], next[r], next_len[r] + 1); W.rec_len[r] = next_len[r]; }
    return ok;
}

iris_v10_decision iris_v10_enroll(const iris_v10_config *cfg, const int16_t q[IRIS_V10_DIM], iris_v10_result *out)
{
    run_t R;
    if (begin(&R, cfg, out)) return IRIS_V10_ABORT;
    iris_v10_decision d = IRIS_V10_ABORT;
    if (start_and_prepare(&R, q, "enroll") == 0) {
        if (enroll_step(&R, "stage", "STAGED") != 7) {
            set_error(&R, "dev", "/enroll/stage", "not_on_all_three");   /* nothing active anywhere: enroll again */
        } else {
            R.out->ms_reserve = elapsed(&R);
            if (enroll_step(&R, "activate", "ENROLLED") == 7) d = IRIS_V10_ACCEPT;
            else set_error(&R, "dev", "/enroll/activate", "incomplete");
            R.out->ms_result = elapsed(&R);
        }
    }
    out->decision = d;
    end();
    return d;
}
