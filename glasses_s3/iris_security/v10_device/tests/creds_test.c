/* Host check of iris_v10_creds_load (no real secrets: fixed dummy values).
 *   cc -std=c99 -Wall -Wextra -Iinclude -Isrc -Ithird_party/monocypher-4.0.2 tests/creds_test.c glasses_s3/iris_v10_creds.c \
 *      glasses_s3/iris_v10_util.c glasses_s3/iris_v10_hd3.c glasses_s3/iris_v10_proto.c third_party/monocypher-4.0.2/monocypher*.c -o .build/creds_test
 * Prints pass/fail counts; exit 0 when every case behaves. */
#include <stdio.h>
#include <string.h>

#include "iris_v10_creds.h"

typedef struct { const char *name; unsigned char data[1600]; size_t len; int present; } item;
static item store[16];
static int n_store;

static void put(const char *name, const void *data, size_t len)
{
    for (int i = 0; i < n_store; ++i)
        if (!strcmp(store[i].name, name)) { memcpy(store[i].data, data, len); store[i].len = len; store[i].present = 1; return; }
    store[n_store].name = name;
    memcpy(store[n_store].data, data, len);
    store[n_store].len = len;
    store[n_store].present = 1;
    ++n_store;
}
static void put_text(const char *name, const char *s) { put(name, s, strlen(s) + 1); }

static int rd(void *ctx, const char *name, void *out, size_t *bytes)
{
    (void)ctx;
    for (int i = 0; i < n_store; ++i)
        if (store[i].present && !strcmp(store[i].name, name)) {
            if (store[i].len > *bytes) return -1;            /* like NVS: buffer too small */
            memcpy(out, store[i].data, store[i].len);
            *bytes = store[i].len;
            return 0;
        }
    return -1;
}

static const char *CERT = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n";
static const char *KEY = "-----BEGIN PRIVATE KEY-----\nMIGH\n-----END PRIVATE KEY-----\n";

static void valid(void)
{
    unsigned char b32[32], b96[96], ver[4] = {7, 0, 0, 0};
    n_store = 0;
    put_text("v10_device", "glass-0001");
    put("v10_version", ver, 4);
    memset(b32, 0x11, 32); put("v10_root", b32, 32);
    memset(b32, 0x22, 32); put("v10_seed", b32, 32);
    memset(b32, 0x33, 32); put("v10_gcp_pub", b32, 32);
    memset(b96, 0x44, 96); put("v10_party_pub", b96, 96);
    put_text("v10_mpc_sha", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef");
    put_text("v10_url_g", "https://g.example:8443");
    put_text("v10_url_a", "https://a.example");
    put_text("v10_url_b", "https://b.example");
    put_text("v10_url_c", "https://c.example");
    put_text("v10_ca", CERT);
    put_text("v10_cert", CERT);
    put_text("v10_key", KEY);
}

static int pass, fail;
static void expect(const char *label, int want_ok, const char *want_which)
{
    iris_v10_creds c;
    const char *which = "unset";
    int r = iris_v10_creds_load(&c, rd, NULL, &which);
    int ok = want_ok ? (r == 0 && which == NULL && c.version == 7 && !strcmp(c.device, "glass-0001"))
                     : (r != 0 && which && !strcmp(which, want_which) && c.version == 0 && c.seed[0] == 0);
    if (ok) ++pass; else { ++fail; printf("FAIL %s: r=%d which=%s\n", label, r, which ? which : "(null)"); }
}

int main(void)
{
    unsigned char z32[32] = {0}, b31[31] = {1}, ver0[4] = {0}, verneg[4] = {0, 0, 0, 0x80};
    valid(); expect("valid", 1, NULL);
    valid(); store[0].present = 0; expect("missing device", 0, "v10_device");
    valid(); put_text("v10_device", "bad id!"); expect("device charset", 0, "v10_device");
    valid(); put_text("v10_device", "0123456789012345678901234567890123456789012345678"); expect("device 49 chars", 0, "v10_device");
    valid(); put("v10_device", "glass\0x", 7); expect("device inner NUL", 0, "v10_device");
    valid(); put("v10_device", "glass", 5); expect("device no NUL", 0, "v10_device");
    valid(); put("v10_version", ver0, 4); expect("version 0", 0, "v10_version");
    valid(); put("v10_version", verneg, 4); expect("version >2^31", 0, "v10_version");
    valid(); put("v10_version", ver0, 3); expect("version 3 bytes", 0, "v10_version");
    valid(); put("v10_root", z32, 32); expect("zero root", 0, "v10_root");
    valid(); put("v10_seed", b31, 31); expect("short seed", 0, "v10_seed");
    valid(); put("v10_seed", z32, 32); expect("zero seed", 0, "v10_seed");
    valid(); put("v10_gcp_pub", b31, 31); expect("short gcp", 0, "v10_gcp_pub");
    valid(); { unsigned char p[96]; memset(p, 0x44, 96); memset(p + 32, 0, 32); put("v10_party_pub", p, 96); }
    expect("zero party B", 0, "v10_party_pub");
    valid(); put_text("v10_mpc_sha", "0123456789ABCDEF0123456789abcdef0123456789abcdef0123456789abcdef"); expect("upper hex", 0, "v10_mpc_sha");
    valid(); put_text("v10_mpc_sha", "0123"); expect("short hex", 0, "v10_mpc_sha");
    valid(); put_text("v10_url_b", "http://b.example"); expect("plain http", 0, "v10_url_b");
    valid(); put_text("v10_url_c", "https://c.example/ x"); expect("space in url", 0, "v10_url_c");
    valid(); put_text("v10_ca", "MIIB"); expect("ca not pem", 0, "v10_ca");
    valid(); put_text("v10_cert", KEY); expect("cert is a key", 0, "v10_cert");
    valid(); put_text("v10_key", CERT); expect("key is a cert", 0, "v10_key");
    valid(); { static char big[700]; memset(big, 'A', sizeof big - 1); memcpy(big, KEY, 28); put_text("v10_key", big); }
    expect("key over capacity", 0, "v10_key");
    printf("creds: %d passed, %d failed\n", pass, fail);
    return fail != 0;
}
