/* PC runner for the board FP32 engine: native GRAY8 sheets to FP32 embeddings. */
#include <stdio.h>
#include <stdlib.h>
#include "fp32_model_program.h"
#include "iris_preprocess.h"
int main(int argc, char **argv)
{
    if (argc != 4) { fprintf(stderr, "usage: runner weights.bin sheets_gray8.bin outputs_fp32.bin\n"); return 2; }
    float *w = malloc(FP32_MODEL_WEIGHT_FLOATS * sizeof(float)), *arena = malloc(FP32_MODEL_ARENA_FLOATS * sizeof(float));
    float *s0 = malloc(FP32_MODEL_SCRATCH_FLOATS * sizeof(float)), *s1 = malloc(FP32_MODEL_SCRATCH_FLOATS * sizeof(float));
    float *wc = malloc(FP32_MODEL_WCACHE_FLOATS * sizeof(float));
    FILE *f = fopen(argv[1], "rb");
    if (!w || !arena || !s0 || !s1 || !wc || !f ||
        fread(w, sizeof(float), FP32_MODEL_WEIGHT_FLOATS, f) != FP32_MODEL_WEIGHT_FLOATS) return 3;
    fclose(f);
    fp32_model_t m = {.ops = fp32_model_ops, .n_ops = FP32_MODEL_OPS, .tensor_size = fp32_model_tensor_size,
                      .tensor_offset = fp32_model_tensor_offset, .n_tensors = FP32_MODEL_TENSORS,
                      .input = FP32_MODEL_INPUT, .output = FP32_MODEL_OUTPUT, .weights = w, .arena = arena, .scratch = {s0, s1}, .wcache = wc};
    FILE *in = fopen(argv[2], "rb"), *out = fopen(argv[3], "wb");
    if (!in || !out) return 4;
    uint8_t sheet[IRIS_MODEL_INPUT_PIXELS];
    size_t bytes;
    while ((bytes = fread(sheet, 1, sizeof(sheet), in)) == sizeof(sheet)) {
        iris_normalize_sheet(sheet, fp32_input(&m));
        if (fp32_run(&m)) return 5;
        if (fwrite(fp32_output(&m), sizeof(float), IRIS_OUTPUT_DIM, out) != IRIS_OUTPUT_DIM) return 6;
    }
    const int read_failed = bytes != 0 || ferror(in);
    fclose(in);
    return (fclose(out) || read_failed) ? 6 : 0;
}
