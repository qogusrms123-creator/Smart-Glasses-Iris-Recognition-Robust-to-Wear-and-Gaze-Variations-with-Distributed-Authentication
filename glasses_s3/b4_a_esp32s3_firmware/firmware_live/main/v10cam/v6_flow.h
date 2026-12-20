/* V6 AI 크롭 + C2 흐름의 C 구현 (reference/iris_flow.py 와 같은 계산).
 * 모델 실행만 빼고 전부 여기서 한다. 모델 입출력은 평면(CHW) float 배열로 주고받는다.
 * 보드(ESP-DL INT8)와 PC 시험(onnxruntime)이 같은 함수를 쓴다. */
#pragma once
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define V6_S1_W 160
#define V6_S1_H 128
#define V6_S1_PAD 4
#define V6_S1_OUT_SCALE 2
#define V6_S1_OW 80
#define V6_S1_OH 64
#define V6_S2 160
#define V6_S2_R 56.0
#define V6_SHEET_W 512
#define V6_SHEET_H 64
#define V6_SHEET_N (V6_SHEET_W * V6_SHEET_H)
#define V6_EMB_DIM 128

/* 흐름 설정 (iris_flow.py 와 같은 값) */
#define V6_HALF_DECODE_MIN_IRIS_PX 192
#define V6_GLARE_LEVEL 200
#define V6_GLARE_MARGIN_PX 6
#define V6_READY_OPENNESS 0.60
#define V6_READY_MAX_MOVE 0.12
#define V6_READY_MAX_RCHANGE 0.10
#define V6_READY_SHARP_REL 0.70
#define V6_READY_SHARP_MIN 10.0
/* V7 촬영 규칙: 버튼마다 연속 3장, 그중 품질 통과(사용 가능) 사진의 벡터만 평균. 1장 이상 통과면 성공 */
#define V6_STREAM_LIMIT 3
#define V6_STREAM_USE 3
#define V6_MIN_OK 1
#define V6_BURST_WAIT_FIRST 2
/* V8: 품질 허들 낮춤 (괄호 안은 V6/V7 값) */
#define V6_MIN_IRIS_RADIUS_PX 30.0      /* (40) 홍채 반지름 최소 px: 더 먼 거리도 받음 */
#define V6_MIN_VALID_FRACTION 0.30      /* (0.45) 펼친 띠에서 쓸 수 있는 부분 최소: 눈꺼풀·반사에 더 가려도 받음 */
#define V6_PUPIL_RATIO_MIN 0.08         /* (0.12) 동공/홍채 반지름 비 */
#define V6_PUPIL_RATIO_MAX 0.85         /* (0.78) */
#define V6_MAX_CENTER_OFFSET 0.35       /* (0.25) 동공 중심 - 홍채 중심 거리 / 홍채 반지름 */
#define V6_MIN_IRIS_ROUNDNESS 0.65      /* (0.75) 홍채 타원 짧은축/긴축 */
#define V6_IRIS_CUT_VERT 0.50           /* (0.35) 홍채가 위아래로 잘려도 되는 비율 (반지름 대비) */

enum {
    V6_OK = 0, V6_NO_EYE, V6_SEG_FAIL, V6_IRIS_CUT, V6_TOO_FAR, V6_BAD_SHAPE, V6_OCCLUDED, V6_ERR_MEMORY
};
const char *v6_status_name(int status);

typedef struct { double sx, sy; int ox, oy, w, h; } v6_letterbox_t;

typedef struct {
    int present;        /* 동공이 온전히 보임 */
    int has_center;     /* 동공은 찾음 (present 가 0 이어도 잘린 동공일 수 있음) */
    double cx, cy, r_iris, r_pupil, openness;
} v6_det_t;

typedef struct { double cx, cy, a, b, phi; } v6_ellipse_t;

typedef struct {
    double r_iris_px, pupil_ratio, valid_fraction, center_offset, iris_roundness;
} v6_quality_t;

/* ---- 공용 영상 처리 (OpenCV 와 같은 계산) */
/* INTER_AREA 축소. 작업 메모리는 함수 안에서 malloc. 반환 0 = 성공 */
int v6_resize_area(const uint8_t *src, int sw, int sh, uint8_t *dst, int dw, int dh);

/* ---- 1단계 */
/* gray (w x h) -> 1단계 입력 128x160 float (정규화 끝, (g/255-0.5)/0.5) + 되돌리기 정보 */
int v6_s1_input(const uint8_t *gray, int w, int h, float *input, v6_letterbox_t *lb);
/* 1단계 출력 (2 x 64 x 80, 평면, 확률) -> 동공·홍채 크기 (원본 좌표) */
int v6_s1_decode(const float *prob, const v6_letterbox_t *lb, v6_det_t *det);

/* ---- 미리보기 선명도 (홍채 고리 라플라시안 분산) */
double v6_sharpness(const uint8_t *gray, int w, int h, const v6_det_t *det);

/* ---- 2단계 */
/* 동공 중심으로 잘라 160x160 float 입력. M (2x3, float32 로 반올림된 값) 을 돌려줌 */
void v6_s2_input(const uint8_t *gray, int w, int h, const v6_det_t *det, float *input, float M[6], double *k);

/* 2단계 출력 (4 x 160 x 160, 평면, 확률) -> 동공·홍채 타원, 러버시트, 마스크, 품질 판정.
 * scale: 이 사진이 원본의 몇 분의 1 로 풀렸는지 (반사광 주변 px 를 원본 기준으로 맞춤).
 * sheet (64x512) 와 valid (64x512, 0/1) 를 채움. 반환: V6_OK 또는 판정 코드 */
/* S2 Lite: 80x80 로짓 (C,h,w) 을 160x160 으로 이중선형 확대 (cv2 INTER_LINEAR / torch align_corners=False 와 같음) */
void v6_upsample2x_linear(const float *in, int C, int h, int w, float *out);

int v6_s2_finish(const uint8_t *gray, int w, int h, int scale, const float *prob, const float M[6], double k,
                 v6_ellipse_t *pupil, v6_ellipse_t *iris, uint8_t *sheet, uint8_t *valid,
                 v6_quality_t *quality);

/* 분할 마스크 (4 x 160 x 160, 0/1) 를 받는 판 (보드: 모델 출력을 바로 마스크로) */
int v6_s2_finish_seg(const uint8_t *gray, int w, int h, int scale, const uint8_t *seg, const float M[6], double k,
                     v6_ellipse_t *pupil, v6_ellipse_t *iris, uint8_t *sheet, uint8_t *valid, v6_quality_t *quality);

/* ---- C2 */
/* 국소 정규화 15x31 (정수 합, 작업 메모리 6KB). out != sheet */
int v6_local_norm(const uint8_t *sheet, const uint8_t *valid, uint8_t *out);
/* 국소 정규화 (c2_preproc.c 와 같음) 후 C2 입력 float 512x64. sheet 는 바뀌지 않음 */
int v6_c2_input(const uint8_t *sheet, const uint8_t *valid, float *input, uint8_t *ln_out);
/* L2 정규화 (제자리) */
void v6_l2_normalize(float *v, int n);

/* Product image: PSRAM eye crop used by v6_s2_input, and its wipe (iris_v10cam.cpp) */
uint8_t *v6_flow_crop(void);
void v6_flow_wipe_scratch(void);

/* c2_preproc.c */
int c2_local_norm(uint8_t *sheet, const uint8_t *valid);

/* ---- 내부 시험용 (PC) */
int v6_fit_ellipse_points(const float *xy, int n, v6_ellipse_t *e);
int v6_largest_contour(const uint8_t *mask, int w, int h, int *xy, int max_points, int *count, double *area);

#ifdef __cplusplus
}
#endif
