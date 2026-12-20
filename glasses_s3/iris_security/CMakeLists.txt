idf_component_register(
    SRCS "core/iris_request.c" "core/iris_template.c" "core/iris_shares.c" "core/iris_auth_flow.c" "core/iris_endpoint.c"
         "esp/iris_esp_services.c" "esp/iris_tls_transport.c" "esp/iris_tls_pool.c"
         "../cancelable_fp32_bridge/fp32_to_int8.c" "../sparse_projection_c/sparse_projection.c"
    INCLUDE_DIRS "include" "../cancelable_fp32_bridge" "../sparse_projection_c"
    REQUIRES nvs_flash freertos efuse
    PRIV_REQUIRES esp_http_client esp_timer lwip mbedtls bootloader_support esp_hw_support heap esp_mm
)
