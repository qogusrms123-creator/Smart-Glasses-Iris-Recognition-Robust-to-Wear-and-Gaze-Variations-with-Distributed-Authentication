idf_component_register(SRCS "cam_scanner.c" "qr_link/iris_qr_frame.c"
                       INCLUDE_DIRS "." "qr_link"
                       REQUIRES esp_wifi esp_netif esp_event nvs_flash mbedtls esp_driver_uart esp_timer
                                esp32-camera quirc esp_psram esp_http_server)
# Strict by default. IQS_WIRELESS_DEMO=1 in the environment at build time adds the demo-only wireless
# conveniences (auto send without a USB host, hotspot view); see cam_scanner.c.
if("$ENV{IQS_WIRELESS_DEMO}" STREQUAL "1")
    target_compile_definitions(${COMPONENT_LIB} PRIVATE IQS_WIRELESS_DEMO=1)
endif()
