/* Line-oriented test driver for iris_v10 (driven by tests/test_vectors.py). One command per stdin line:
 *   sha <hex>                     -> hex digest
 *   hmac <keyhex> <hex>           -> hex mac
 *   key <roothex> <device> <ver>  -> hex K
 *   hd3 <keyhex> <1024 hex = 128 float32 little-endian> -> 128 comma-separated ints (or ERR)
 *   pub <seedhex>                 -> hex public key
 *   sign <seedhex> <hex>          -> hex signature (via the library's verify path too)
 *   env <pubhex> <json...>        -> OK <body> | BAD
 *   b64 <hex>                     -> base64, then decodes it back and checks
 */
#include "iris_v10.h"
#include "../src/iris_v10_internal.h"
#include "monocypher-ed25519.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static size_t unhex(const char *s, uint8_t *out, size_t cap)
{
    size_t n = strlen(s) / 2;
    if (n > cap) n = cap;
    for (size_t i = 0; i < n; ++i) { unsigned v; sscanf(s + 2 * i, "%2x", &v); out[i] = (uint8_t)v; }
    return n;
}

static void phex(const uint8_t *p, size_t n) { for (size_t i = 0; i < n; ++i) printf("%02x", p[i]); printf("\n"); }

static char line[1 << 16];
static uint8_t buf[1 << 15], buf2[1 << 15];

int main(void)
{
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\n")] = 0;
        char *cmd = strtok(line, " "), *a = strtok(NULL, " "), *b = strtok(NULL, " "), *c = strtok(NULL, " ");
        if (!cmd) continue;
        if (!strcmp(cmd, "sha")) {
            uint8_t d[32]; size_t n = a ? unhex(a, buf, sizeof buf) : 0;
            iris_v10_sha256(buf, n, d); phex(d, 32);
        } else if (!strcmp(cmd, "hmac")) {
            uint8_t d[32]; size_t kn = unhex(a, buf2, sizeof buf2), n = b ? unhex(b, buf, sizeof buf) : 0;
            iris_v10_hmac_sha256(buf2, kn, buf, n, d); phex(d, 32);
        } else if (!strcmp(cmd, "key")) {
            uint8_t root[32], k[32]; unhex(a, root, 32);
            iris_v10_derive_key(root, b, atoi(c), k); phex(k, 32);
        } else if (!strcmp(cmd, "hd3")) {
            uint8_t k[32]; float e[128]; int16_t q[128];
            unhex(a, k, 32); unhex(b, buf, 512); memcpy(e, buf, 512);
            if (iris_v10_hd3_q10(e, k, q)) { printf("ERR\n"); }
            else { for (int i = 0; i < 128; ++i) printf(i ? ",%d" : "%d", q[i]); printf("\n"); }
        } else if (!strcmp(cmd, "pub")) {
            uint8_t s[32], p[32]; unhex(a, s, 32); iris_v10_public_key(s, p); phex(p, 32);
        } else if (!strcmp(cmd, "sign")) {
            uint8_t s[32], sk[64], p[32], sig[64]; unhex(a, s, 32);
            size_t n = b ? unhex(b, buf, sizeof buf) : 0;
            crypto_ed25519_key_pair(sk, p, s);
            crypto_ed25519_sign(sig, sk, buf, n);
            if (crypto_ed25519_check(sig, p, buf, n)) printf("SELFCHECK_FAIL\n"); else phex(sig, 64);
        } else if (!strcmp(cmd, "env")) {
            uint8_t p[32]; const char *body; size_t bl;
            unhex(a, p, 32);
            const char *json = line + strlen(cmd) + 1 + strlen(a) + 1;
            if (b) b[strlen(b)] = ' ';          /* undo strtok inside the JSON */
            if (c) c[strlen(c)] = ' ';
            if (iris_v10_verify_envelope(json, strlen(json), p, &body, &bl)) printf("BAD\n");
            else printf("OK %.*s\n", (int)bl, body);
        } else if (!strcmp(cmd, "b64")) {
            size_t n = a ? unhex(a, buf, sizeof buf) : 0;
            static char enc[1 << 16];
            size_t m = iris_v10_b64_encode(buf, n, enc);
            long back = iris_v10_b64_decode(enc, m, buf2, sizeof buf2);
            printf("%s %s\n", enc, back == (long)n && !memcmp(buf, buf2, n) ? "RT" : "RTFAIL");
        } else printf("?\n");
        fflush(stdout);
    }
    return 0;
}
