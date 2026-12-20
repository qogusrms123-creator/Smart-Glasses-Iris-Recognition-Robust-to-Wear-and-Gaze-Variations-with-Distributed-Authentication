// QR trigger lines from the glasses' ESP32-CAM (OnboardQR_WiFi firmware), VIRTUAL-eFUSE REHEARSAL ONLY.
// The camera board prints one line per decoded QR code on its UART0 ("QR: <content>"); its TX is wired
// to the S3's UART1 RX (GPIO44, 115200 8N1). The line only starts a request: its content is never
// sent, stored or used for the decision. Pure C so that it can be tested on the host.
#pragma once
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

#define IRIS_QR_PREFIX "QR: "
#define IRIS_QR_CONTENT_MAX 96     // longer content is refused (the line is dropped)

enum iris_qr_kind { IRIS_QR_IGNORE = 0, IRIS_QR_VERIFY = 1, IRIS_QR_ENROLL = 2 };

// line: bytes without the line ending. Returns IRIS_QR_IGNORE for anything that is not
// "QR: " + 1..IRIS_QR_CONTENT_MAX bytes with no control characters (the camera's boot and
// Wi-Fi messages, noise, an empty or oversized code). Content "enroll" (any case) asks
// for an enrollment; every other code asks for a verification.
enum iris_qr_kind iris_qr_parse(const char *line, size_t length);

#ifdef __cplusplus
}
#endif
