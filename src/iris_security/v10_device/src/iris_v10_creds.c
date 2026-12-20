/* Load the V10 credentials (see iris_v10_creds.h). Strict: exact sizes, NUL-terminated text that
 * fills its blob, https URLs, lowercase hex, PEM framing, no all-zero secrets. */
#include "iris_v10_creds.h"

#include <string.h>

#include "iris_v10.h"

static int read_exact(iris_v10_blob_read_fn read, void *ctx, const char *name, void *out, size_t want)
{
    size_t n = want;
    return read(ctx, name, out, &n) == 0 && n == want ? 0 : -1;
}

/* text blob: 1 <= strlen < cap, stored length == strlen + 1 */
static int read_text(iris_v10_blob_read_fn read, void *ctx, const char *name, char *out, size_t cap)
{
    size_t n = cap;
    if (read(ctx, name, out, &n) != 0 || n < 2 || n > cap) return -1;
    if (out[n - 1] != '\0' || memchr(out, '\0', n - 1)) return -1;
    return 0;
}

static int all_zero(const uint8_t *p, size_t n)
{
    uint8_t acc = 0;
    for (size_t i = 0; i < n; ++i) acc |= p[i];
    return acc == 0;
}

static int device_ok(const char *d)
{
    size_t n = strlen(d);
    if (n < 1 || n > 48) return 0;
    for (size_t i = 0; i < n; ++i) {
        char ch = d[i];
        if (!((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') || ch == '_' || ch == '-'))
            return 0;
    }
    return 1;
}

static int hex64_ok(const char *h)
{
    if (strlen(h) != 64) return 0;
    for (int i = 0; i < 64; ++i)
        if (!((h[i] >= '0' && h[i] <= '9') || (h[i] >= 'a' && h[i] <= 'f'))) return 0;
    return 1;
}

static int url_ok(const char *u)
{
    if (strncmp(u, "https://", 8) != 0 || strlen(u) < 9) return 0;
    for (const char *p = u; *p; ++p)
        if (*p <= ' ' || *p >= 0x7f) return 0;
    return 1;
}

static int pem_ok(const char *pem, const char *label)
{
    char begin[48];
    size_t n = strlen(label);
    if (n > 30) return 0;
    memcpy(begin, "-----BEGIN ", 11);
    memcpy(begin + 11, label, n);
    memcpy(begin + 11 + n, "-----", 6);
    return strncmp(pem, begin, strlen(begin)) == 0 && strstr(pem, "-----END ") != NULL;
}

int iris_v10_creds_load(iris_v10_creds *c, iris_v10_blob_read_fn read, void *ctx, const char **which)
{
    static const char *const url_names[4] = {"v10_url_g", "v10_url_a", "v10_url_b", "v10_url_c"};
    const char *bad = NULL;
    uint8_t version[4];
    if (!c || !read) { if (which) *which = "argument"; return -1; }
    memset(c, 0, sizeof *c);
#define NEED(cond, name) do { if (!bad && !(cond)) bad = (name); } while (0)
    NEED(read_text(read, ctx, "v10_device", c->device, sizeof c->device) == 0 && device_ok(c->device), "v10_device");
    if (!bad && read_exact(read, ctx, "v10_version", version, 4) == 0) {
        uint32_t v = (uint32_t)version[0] | (uint32_t)version[1] << 8 | (uint32_t)version[2] << 16 | (uint32_t)version[3] << 24;
        NEED(v >= 1 && v <= 0x7fffffffu, "v10_version");
        c->version = (int)v;
    } else {
        NEED(0, "v10_version");
    }
    NEED(read_exact(read, ctx, "v10_root", c->root, 32) == 0 && !all_zero(c->root, 32), "v10_root");
    NEED(read_exact(read, ctx, "v10_seed", c->seed, 32) == 0 && !all_zero(c->seed, 32), "v10_seed");
    NEED(read_exact(read, ctx, "v10_gcp_pub", c->gcp_pub, 32) == 0 && !all_zero(c->gcp_pub, 32), "v10_gcp_pub");
    NEED(read_exact(read, ctx, "v10_party_pub", c->party_pub, 96) == 0 && !all_zero(c->party_pub[0], 32) &&
         !all_zero(c->party_pub[1], 32) && !all_zero(c->party_pub[2], 32), "v10_party_pub");
    NEED(read_text(read, ctx, "v10_mpc_sha", c->mpc_source_sha256, sizeof c->mpc_source_sha256) == 0 &&
         hex64_ok(c->mpc_source_sha256), "v10_mpc_sha");
    for (int i = 0; i < 4; ++i)
        NEED(read_text(read, ctx, url_names[i], c->url[i], sizeof c->url[i]) == 0 && url_ok(c->url[i]), url_names[i]);
    NEED(read_text(read, ctx, "v10_ca", c->server_ca, sizeof c->server_ca) == 0 && pem_ok(c->server_ca, "CERTIFICATE"), "v10_ca");
    NEED(read_text(read, ctx, "v10_cert", c->client_cert, sizeof c->client_cert) == 0 &&
         pem_ok(c->client_cert, "CERTIFICATE"), "v10_cert");
    NEED(read_text(read, ctx, "v10_key", c->client_key, sizeof c->client_key) == 0 &&
         (pem_ok(c->client_key, "PRIVATE KEY") || pem_ok(c->client_key, "EC PRIVATE KEY")), "v10_key");
#undef NEED
    iris_v10_secure_zero(version, sizeof version);
    if (bad) {
        iris_v10_creds_wipe(c);
        if (which) *which = bad;
        return -1;
    }
    if (which) *which = NULL;
    return 0;
}

void iris_v10_creds_wipe(iris_v10_creds *c)
{
    if (c) iris_v10_secure_zero(c, sizeof *c);
}
