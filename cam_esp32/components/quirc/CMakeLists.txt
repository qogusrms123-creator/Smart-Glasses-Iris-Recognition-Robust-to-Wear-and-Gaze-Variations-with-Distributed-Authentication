# quirc QR decoder (ISC licence, see LICENSE), unchanged copy of the one in the team's OnboardQR_WiFi sketch.
idf_component_register(SRCS "quirc.c" "decode.c" "identify.c" "version_db.c" INCLUDE_DIRS ".")
target_compile_options(${COMPONENT_LIB} PRIVATE -Wno-error -Wno-sign-compare -Wno-unused-variable)
