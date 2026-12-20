# ESP32-CAM QR scanner for the payment demo: quirc decoding, live preview over USB serial, and the
# ESP-NOW trigger to the glasses (same link and frame as ../cam_sender). See README.md.
cmake_minimum_required(VERSION 3.16)
set(IRIS_FW_COMPONENTS "${CMAKE_CURRENT_LIST_DIR}/../../../b4_a_esp32s3_firmware/firmware_live/managed_components")
set(EXTRA_COMPONENT_DIRS "${IRIS_FW_COMPONENTS}/esp32-camera" "${IRIS_FW_COMPONENTS}/esp_jpeg")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(iris_qr_cam_scanner)
