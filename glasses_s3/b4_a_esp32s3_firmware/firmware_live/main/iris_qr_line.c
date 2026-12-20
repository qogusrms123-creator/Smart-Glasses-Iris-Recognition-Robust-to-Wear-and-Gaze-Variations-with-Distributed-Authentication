#include "iris_qr_line.h"

#include <string.h>

enum iris_qr_kind iris_qr_parse(const char *line, size_t length)
{
    const size_t prefix = sizeof IRIS_QR_PREFIX - 1;
    if (!line || length <= prefix || memcmp(line, IRIS_QR_PREFIX, prefix) != 0) return IRIS_QR_IGNORE;
    const char *content = line + prefix;
    const size_t n = length - prefix;
    if (n > IRIS_QR_CONTENT_MAX) return IRIS_QR_IGNORE;
    for (size_t i = 0; i < n; ++i) {
        const unsigned char c = (unsigned char)content[i];
        if (c < 0x20 || c == 0x7f) return IRIS_QR_IGNORE;    // control bytes: noise or a torn line
    }
    static const char enroll[] = "enroll";
    if (n == sizeof enroll - 1) {
        size_t i = 0;
        while (i < n && (content[i] | 0x20) == enroll[i]) ++i;
        if (i == n) return IRIS_QR_ENROLL;
    }
    return IRIS_QR_VERIFY;
}
