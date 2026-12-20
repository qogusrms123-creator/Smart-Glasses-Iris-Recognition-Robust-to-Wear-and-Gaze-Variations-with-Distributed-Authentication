# ESP-IDF component: glasses-side V10 client (portable core + esp_http_client mTLS transport).
# Host builds (Mac tests) compile glasses_s3/ + third_party/ directly, see README_KO.md.
idf_component_register(
    SRCS "glasses_s3/iris_v10_util.c" "glasses_s3/iris_v10_hd3.c" "glasses_s3/iris_v10_proto.c" "glasses_s3/iris_v10_creds.c" "esp/iris_v10_esp.c" "esp/iris_v10_esp_creds.c"
         "third_party/monocypher-4.0.2/monocypher.c" "third_party/monocypher-4.0.2/monocypher-ed25519.c"
    INCLUDE_DIRS "include" "esp"
    PRIV_INCLUDE_DIRS "src" "third_party/monocypher-4.0.2"
    PRIV_REQUIRES esp_http_client esp-tls esp_timer esp_hw_support freertos esp_psram nvs_flash esp_partition
)
# HD3 must stay bit-exact with tests/hd3_spec.py: no fused multiply-add contraction.
target_compile_options(${COMPONENT_LIB} PRIVATE -ffp-contract=off)
# The ~40 KB protocol workspace goes to PSRAM when the image allows .bss there.
if(CONFIG_SPIRAM_ALLOW_BSS_SEG_EXTERNAL_MEMORY)
    target_compile_definitions(${COMPONENT_LIB} PRIVATE "IRIS_V10_WORK_ATTR=EXT_RAM_BSS_ATTR")
endif()
