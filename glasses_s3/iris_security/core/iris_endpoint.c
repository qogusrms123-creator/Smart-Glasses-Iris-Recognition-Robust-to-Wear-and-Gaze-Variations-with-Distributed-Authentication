#include "iris_security.h"
#include <string.h>

static bool host_char(char c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-';
}

static bool valid_host(const char *s)
{
    if (!*s) return false;
    for (; *s; ++s) if (!host_char(*s)) return false;
    return true;
}

int iris_parse_endpoint(char *text, const char **host, uint16_t *port, const char **name)
{
    if (!text || !host || !port || !name) return -1;
    char *field[3] = {0};
    unsigned count = 0;
    for (char *p = text; *p;) {
        while (*p == ' ') *p++ = '\0';
        if (!*p) break;
        if (count == 3) return -1;
        field[count++] = p;
        while (*p && *p != ' ') ++p;
    }
    if (count < 2 || !valid_host(field[0]) || (count == 3 && !valid_host(field[2]))) return -1;
    unsigned long value = 0;
    for (const char *d = field[1]; *d; ++d) {
        if (*d < '0' || *d > '9' || value > 65535) return -1;
        value = value * 10 + (unsigned long)(*d - '0');
    }
    if (value == 0 || value > 65535) return -1;
    *host = field[0];
    *port = (uint16_t)value;
    *name = count == 3 ? field[2] : field[0];
    return 0;
}
