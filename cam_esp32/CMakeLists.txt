# ESP32-CAM QR scanner for the payment demo: quirc decoding, live preview over USB serial, and the
# ESP-NOW trigger to the glasses (same link and frame as the glasses, main/qr_link/). See README.md.
cmake_minimum_required(VERSION 3.16)
# Camera and JPEG components are vendored in components/ (same versions as the glasses firmware).
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(iris_qr_cam_scanner)
