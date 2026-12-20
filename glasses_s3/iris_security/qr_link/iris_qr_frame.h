// QR trigger frame between the glasses' ESP32-CAM and the ESP32-S3 over ESP-NOW (rehearsal, 2026-12-19).
// The camera board sends one frame per decoded QR code; the S3 checks it and starts one iris request.
// The frame only starts a request: identity is decided by the iris + V10 MPC, never by the QR code.
//
// Security (QR_TRIGGER_20261219.md):
//   - ESP-NOW unicast between two pinned MAC addresses, CCMP-encrypted with a per-peer LMK (and PMK).
//   - HMAC-SHA256 tag (16 bytes) over the frame and both MAC addresses: forged frames are dropped.
//   - Strictly increasing 32-bit counter, kept in NVS on both boards: replayed frames are dropped.
//   - PMK, LMK and the HMAC key are derived from one 32-byte link key (provision/qr_link_kit.py):
//     S3 encrypted NVS (iris_secrets "qr_link"), camera NVS (namespace iris_qr).
//   - The QR content never leaves the camera: only the first 16 bytes of its SHA-256.
// No heap: SHA-256 contexts live on the stack, so the S3's TLS pool is not touched between requests.
#pragma once
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define IQR_LINK_BYTES 32
#define IQR_TAG_BYTES 16
#define IQR_DIGEST_BYTES 16

enum iqr_kind { IQR_VERIFY = 1, IQR_ENROLL = 2, IQR_PING = 3 };

typedef struct __attribute__((packed)) {
    uint8_t magic[4];                 // "IQR1"
    uint8_t kind;                     // enum iqr_kind
    uint8_t reserved[3];              // zero
    uint32_t counter;                 // little endian, strictly increasing per link
    uint8_t qr_digest[IQR_DIGEST_BYTES];
    uint8_t tag[IQR_TAG_BYTES];       // HMAC-SHA256(mac_key, bytes 0..27 || camera MAC || S3 MAC)[0..15]
} iqr_frame_t;                        // 44 bytes

typedef struct {
    uint8_t pmk[16];                  // ESP-NOW primary master key
    uint8_t lmk[16];                  // ESP-NOW local master key of the peer
    uint8_t mac_key[32];              // HMAC key
} iqr_keys_t;

void iqr_wipe(void *p, size_t n);
void iqr_derive(const uint8_t link[IQR_LINK_BYTES], iqr_keys_t *keys);
void iqr_build(const iqr_keys_t *keys, enum iqr_kind kind, uint32_t counter, const void *qr, size_t qr_bytes,
               const uint8_t cam_mac[6], const uint8_t s3_mac[6], iqr_frame_t *out);
// 0: authentic frame of a known kind (the caller still checks the counter); -1 otherwise.
int iqr_check(const iqr_keys_t *keys, const iqr_frame_t *frame, const uint8_t cam_mac[6], const uint8_t s3_mac[6]);

#ifdef __cplusplus
}
#endif
