idf_component_register(SRCS "cam_scanner.c" "../../iris_qr_frame.c"
                       INCLUDE_DIRS "." "../.."
                       REQUIRES esp_wifi esp_netif esp_event nvs_flash mbedtls esp_driver_uart esp_timer
                                esp32-camera quirc esp_psram esp_http_server)
