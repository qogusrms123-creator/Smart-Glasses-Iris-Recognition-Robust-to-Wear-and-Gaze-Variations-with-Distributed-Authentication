# ESP32-CAM side of the ESP-NOW QR trigger (rehearsal). Build: idf.py set-target esp32 && idf.py build
cmake_minimum_required(VERSION 3.16)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(iris_qr_cam_sender)
