/* Mac host runner for the device library: the same iris_v10 code as the firmware, libcurl as transport.
 *
 *   v10_host auth|enroll --device D --version V --trust DIR --key DEVICE.pem --mpc-source iris_final.mpc
 *            --root ROOT32.bin --emb EMB.f32 (128 x float32 LE)        [the device step runs here: HD3 + Q10]
 *            [--gcp URL] [--a URL] [--b URL] [--c URL]                  (default: tailnet http://IP:port)
 *            [--cacert PEM --cert PEM --certkey PEM | --cert X.p12 --certpass-file F]   (mTLS ingress)
 *            [--resolve HOST:PORT:ADDR]... (pin a name to an address, e.g. the public Funnel IP)
 *            [--tamper ROLE:PATH]                                       (flip one signature char in that reply)
 * Prints one JSON line. Exit 0 ACCEPT, 1 DENY, 2 ABORT (same contract as glass_client.py).
 */
#define _DARWIN_C_SOURCE 1
#include "iris_v10.h"
#include "../src/iris_v10_internal.h"

#include <curl/curl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef struct {
    char base[4][200];
    CURL *easy[4];
    CURLM *multi;
    const char *cacert, *cert, *certkey;
    char certpass[80];
    struct curl_slist *resolve;
    char tamper_role;
    const char *tamper_path;
    int tampered;
    unsigned requests;
} host_t;

static long read_file(const char *path, void *buf, size_t cap);

static size_t on_data(char *p, size_t s, size_t n, void *u)
{
    iris_v10_http *h = u;
    size_t len = s * n, room = h->resp_cap - h->resp_len;
    memcpy(h->resp + h->resp_len, p, len < room ? len : room);
    h->resp_len += len < room ? len : room;
    return len;                       /* overflow shows as resp_len == resp_cap: the library rejects it */
}

static int http(void *ctx, iris_v10_http *reqs, size_t n)
{
    host_t *H = ctx;
    struct curl_slist *hdr[3] = {0};
    char url[300], auth[100];
    for (size_t i = 0; i < n; ++i) {
        iris_v10_http *r = &reqs[i];
        CURL *e = H->easy[r->target];
        curl_easy_reset(e);
        snprintf(url, sizeof url, "%s%s", H->base[r->target], r->path);
        curl_easy_setopt(e, CURLOPT_URL, url);
        curl_easy_setopt(e, CURLOPT_WRITEFUNCTION, on_data);
        curl_easy_setopt(e, CURLOPT_WRITEDATA, r);
        curl_easy_setopt(e, CURLOPT_PRIVATE, r);
        curl_easy_setopt(e, CURLOPT_CONNECTTIMEOUT_MS, 5000L);
        curl_easy_setopt(e, CURLOPT_TIMEOUT_MS, 12000L);
        curl_easy_setopt(e, CURLOPT_NOSIGNAL, 1L);
        hdr[i] = curl_slist_append(NULL, "Expect:");           /* no 100-continue round trip */
        if (r->body) {
            hdr[i] = curl_slist_append(hdr[i], "Content-Type: application/json");
            curl_easy_setopt(e, CURLOPT_POSTFIELDS, r->body);
            curl_easy_setopt(e, CURLOPT_POSTFIELDSIZE, (long)r->body_len);
        } else {
            curl_easy_setopt(e, CURLOPT_HTTPGET, 1L);
        }
        if (r->bearer) {
            snprintf(auth, sizeof auth, "Authorization: Bearer %s", r->bearer);
            hdr[i] = curl_slist_append(hdr[i], auth);
        }
        curl_easy_setopt(e, CURLOPT_HTTPHEADER, hdr[i]);
        if (H->cacert) {
            curl_easy_setopt(e, CURLOPT_CAINFO, H->cacert);
            curl_easy_setopt(e, CURLOPT_SSL_VERIFYPEER, 1L);
            curl_easy_setopt(e, CURLOPT_SSL_VERIFYHOST, 2L);
        }
        if (H->cert) {
            size_t cl = strlen(H->cert);
            curl_easy_setopt(e, CURLOPT_SSLCERT, H->cert);
            if (cl > 4 && !strcmp(H->cert + cl - 4, ".p12")) {     /* SecureTransport: PKCS#12 + password */
                curl_easy_setopt(e, CURLOPT_SSLCERTTYPE, "P12");
                curl_easy_setopt(e, CURLOPT_KEYPASSWD, H->certpass);
            } else {
                curl_easy_setopt(e, CURLOPT_SSLKEY, H->certkey);
            }
        }
        if (H->resolve) curl_easy_setopt(e, CURLOPT_RESOLVE, H->resolve);
        r->resp_len = 0;
        r->status = 0;
        curl_multi_add_handle(H->multi, e);
        H->requests++;
    }
    int running = 1;
    while (running) {
        curl_multi_perform(H->multi, &running);
        if (running) curl_multi_poll(H->multi, NULL, 0, 200, NULL);
    }
    CURLMsg *m;
    int left;
    while ((m = curl_multi_info_read(H->multi, &left)))
        if (m->msg == CURLMSG_DONE) {
            iris_v10_http *r;
            long code = 0;
            curl_easy_getinfo(m->easy_handle, CURLINFO_PRIVATE, (char **)&r);
            if (m->data.result == CURLE_OK) curl_easy_getinfo(m->easy_handle, CURLINFO_RESPONSE_CODE, &code);
            r->status = (int)code;
        }
    for (size_t i = 0; i < n; ++i) {
        curl_multi_remove_handle(H->multi, H->easy[reqs[i].target]);
        curl_slist_free_all(hdr[i]);
        iris_v10_http *r = &reqs[i];
        char role = "GABC"[r->target];
        if (H->tamper_path && role == H->tamper_role && strstr(r->path, H->tamper_path) && r->resp_len) {
            char *s = memmem(r->resp, r->resp_len, "\"sig\":\"", 7);
            if (s && s + 12 < r->resp + r->resp_len) { s[10] = s[10] == 'A' ? 'B' : 'A'; H->tampered++; }
        }
    }
    return 0;
}

static int rnd(void *ctx, uint8_t *out, size_t n) { (void)ctx; arc4random_buf(out, n); return 0; }
static void slp(void *ctx, unsigned ms) { (void)ctx; usleep(ms * 1000u); }
static int64_t now_s(void *ctx) { (void)ctx; return (int64_t)time(NULL); }
static uint32_t now_ms(void *ctx)
{
    (void)ctx;
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint32_t)(t.tv_sec * 1000 + t.tv_nsec / 1000000);
}

static long read_file(const char *path, void *buf, size_t cap)
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    size_t n = fread(buf, 1, cap, f);
    fclose(f);
    return (long)n;
}

/* PEM (PKCS#8 private / SPKI public) Ed25519 -> raw 32 bytes */
static int pem_ed25519(const char *path, int private_key, uint8_t out[32])
{
    static const uint8_t pk8[16] = {0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20};
    static const uint8_t spki[12] = {0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00};
    char pem[2048], b64[2048];
    uint8_t der[128];
    long n = read_file(path, pem, sizeof pem - 1), m = 0;
    if (n <= 0) return -1;
    pem[n] = 0;
    char *p = strstr(pem, "-----\n");
    if (!p) return -1;
    for (p += 6; *p && *p != '-'; ++p)
        if (*p != '\n' && *p != '\r') b64[m++] = *p;
    long d = iris_v10_b64_decode(b64, (size_t)m, der, sizeof der);
    iris_v10_secure_zero(pem, sizeof pem); iris_v10_secure_zero(b64, sizeof b64);
    const uint8_t *pre = private_key ? pk8 : spki;
    size_t pl = private_key ? sizeof pk8 : sizeof spki;
    int ok = d == (long)(pl + 32) && !memcmp(der, pre, pl);
    if (ok) memcpy(out, der + pl, 32);
    iris_v10_secure_zero(der, sizeof der);
    return ok ? 0 : -1;
}

int main(int argc, char **argv)
{
    if (argc < 2) { fprintf(stderr, "usage: v10_host auth|enroll --device ...\n"); return 2; }
    const char *op = argv[1], *trust = NULL, *key = NULL, *mpc = NULL, *root_f = NULL, *emb_f = NULL, *tamper = NULL;
    static host_t H;
    iris_v10_config cfg;
    memset(&cfg, 0, sizeof cfg);
    snprintf(H.base[0], 200, "http://100.68.99.44:18810");
    snprintf(H.base[1], 200, "http://100.68.99.44:18811");
    snprintf(H.base[2], 200, "http://100.73.247.20:18811");
    snprintf(H.base[3], 200, "http://100.116.230.106:18811");
    for (int i = 2; i + 1 < argc; i += 2) {
        const char *k = argv[i], *v = argv[i + 1];
        if (!strcmp(k, "--device")) cfg.device = v;
        else if (!strcmp(k, "--version")) cfg.version = atoi(v);
        else if (!strcmp(k, "--trust")) trust = v;
        else if (!strcmp(k, "--key")) key = v;
        else if (!strcmp(k, "--mpc-source")) mpc = v;
        else if (!strcmp(k, "--root")) root_f = v;
        else if (!strcmp(k, "--emb")) emb_f = v;
        else if (!strcmp(k, "--gcp")) snprintf(H.base[0], 200, "%s", v);
        else if (!strcmp(k, "--a")) snprintf(H.base[1], 200, "%s", v);
        else if (!strcmp(k, "--b")) snprintf(H.base[2], 200, "%s", v);
        else if (!strcmp(k, "--c")) snprintf(H.base[3], 200, "%s", v);
        else if (!strcmp(k, "--cacert")) H.cacert = v;
        else if (!strcmp(k, "--cert")) H.cert = v;
        else if (!strcmp(k, "--certkey")) H.certkey = v;
        else if (!strcmp(k, "--certpass-file")) {
            long pn = read_file(v, H.certpass, sizeof H.certpass - 1);
            H.certpass[pn > 0 ? pn : 0] = 0;
        }
        else if (!strcmp(k, "--tamper")) tamper = v;
        else if (!strcmp(k, "--resolve")) H.resolve = curl_slist_append(H.resolve, v);   /* host:port:addr */
        else { fprintf(stderr, "unknown option %s\n", k); return 2; }
    }
    if (tamper && strlen(tamper) > 2 && tamper[1] == ':') { H.tamper_role = tamper[0]; H.tamper_path = tamper + 2; }
    char path[600];
    static const char *pubs[4] = {"gcp_session.pub.pem", "party_A.pub.pem", "party_B.pub.pem", "party_C.pub.pem"};
    for (int i = 0; i < 4; ++i) {
        snprintf(path, sizeof path, "%s/%s", trust ? trust : ".", pubs[i]);
        if (pem_ed25519(path, 0, i ? cfg.party_pub[i - 1] : cfg.gcp_pub)) { fprintf(stderr, "bad pin %s\n", path); return 2; }
    }
    if (!key || pem_ed25519(key, 1, cfg.device_seed)) { fprintf(stderr, "bad device key\n"); return 2; }
    static uint8_t src[1 << 20];
    long sn = mpc ? read_file(mpc, src, sizeof src) : -1;
    if (sn <= 0) { fprintf(stderr, "need --mpc-source\n"); return 2; }
    uint8_t d[32], root[32];
    iris_v10_sha256(src, (size_t)sn, d);
    iris_v10_hex(d, 32, cfg.mpc_source_sha256);

    /* device step: C2 embedding -> HD3(K_dev,v) -> Q10 */
    float emb[IRIS_V10_DIM];
    int16_t q[IRIS_V10_DIM];
    uint8_t K[32];
    if (!root_f || read_file(root_f, root, 32) != 32 || !emb_f || read_file(emb_f, emb, sizeof emb) != (long)sizeof emb) {
        fprintf(stderr, "need --root (32 bytes) and --emb (512 bytes)\n");
        return 2;
    }
    uint32_t t_dev = now_ms(NULL);
    iris_v10_derive_key(root, cfg.device, cfg.version, K);
    int hr = iris_v10_hd3_q10(emb, K, q);
    t_dev = now_ms(NULL) - t_dev;
    iris_v10_secure_zero(root, sizeof root); iris_v10_secure_zero(K, sizeof K); iris_v10_secure_zero(emb, sizeof emb);
    if (hr) { fprintf(stderr, "hd3 failed\n"); return 2; }

    curl_global_init(CURL_GLOBAL_DEFAULT);
    H.multi = curl_multi_init();
    for (int i = 0; i < 4; ++i) H.easy[i] = curl_easy_init();
    cfg.http = http; cfg.random = rnd; cfg.sleep = slp; cfg.now = now_s; cfg.now_ms = now_ms; cfg.ctx = &H;
    cfg.poll_ms = 100; cfg.timeout_ms = 60000; cfg.reserve_wait_ms = 25000;

    iris_v10_result r;
    iris_v10_decision dec = !strcmp(op, "enroll") ? iris_v10_enroll(&cfg, q, &r) : iris_v10_auth(&cfg, q, &r);
    iris_v10_secure_zero(q, sizeof q);
    iris_v10_secure_zero(cfg.device_seed, sizeof cfg.device_seed);
    printf("{\"op\":\"%s\",\"decision\":\"%s\",\"session\":\"%s\",\"error\":\"%s\",\"ms\":{\"device\":%u,\"ticket\":%u,"
           "\"nonce\":%u,\"prepare\":%u,\"reserve\":%u,\"run\":%u,\"result\":%u},\"status_polls\":%u,\"requests\":%u,"
           "\"tampered\":%d}\n",
           op, dec == IRIS_V10_ACCEPT ? "ACCEPT" : dec == IRIS_V10_DENY ? "DENY" : "ABORT", r.session, r.error, t_dev,
           r.ms_ticket, r.ms_nonce, r.ms_prepare, r.ms_reserve, r.ms_run, r.ms_result, r.status_polls, H.requests,
           H.tampered);
    for (int i = 0; i < 4; ++i) curl_easy_cleanup(H.easy[i]);
    curl_multi_cleanup(H.multi);
    curl_global_cleanup();
    return (int)dec;
}
