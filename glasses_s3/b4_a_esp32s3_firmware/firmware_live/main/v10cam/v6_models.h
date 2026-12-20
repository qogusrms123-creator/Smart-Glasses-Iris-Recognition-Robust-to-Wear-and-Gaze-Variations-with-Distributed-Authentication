#pragma once
#include <stddef.h>
#include <stdint.h>

/* ESP-DL INT8 모델 3개 (S3 .espdl, 펌웨어 rodata 에 들어 있음) */
enum { V6_MODEL_S1 = 0, V6_MODEL_S2 = 1, V6_MODEL_C2 = 2, V6_MODEL_COUNT = 3 };

struct V6ModelInfo {
    int in_h, in_w, in_c, out_c, out_h, out_w;   /* 출력: C2 는 out_c=128, out_h=out_w=1 */
    int in_exp, out_exp;
    size_t param_bytes;
    int64_t load_us;
    size_t psram_bytes;
};

/* 모델 3개 불러오기. 실패한 모델은 건너뛰고 false (나머지는 계속 불러옴) */
bool v6_models_init(V6ModelInfo info[V6_MODEL_COUNT]);
/* 입력: 평면 float (정규화 끝, 1 채널 H x W), 출력: 평면 float (C x H x W, 확률 또는 벡터). 반환 걸린 시간 us (<0 = 실패) */
int64_t v6_model_run(int which, const float *input, float *output);
const char *v6_model_name(int which);
/* 출력 확률 > 0.5 를 바로 0/1 마스크 (평면 C x H x W) 로 */
int64_t v6_model_run_mask(int which, const float *input, uint8_t *mask);
bool v6_model_ready(int which);
