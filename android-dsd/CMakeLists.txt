cmake_minimum_required(VERSION 3.20)
project(sdr_dsd_fme C CXX)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

set(DSD_SRC "${CMAKE_CURRENT_SOURCE_DIR}/src/dsd-fme")
set(MBE_SRC "${CMAKE_CURRENT_SOURCE_DIR}/src/mbelib")
set(STUBS "${CMAKE_CURRENT_SOURCE_DIR}/stubs")

file(GLOB DSD_SOURCES "${DSD_SRC}/src/*.c" "${DSD_SRC}/src/*.cpp")
# Not needed by SDR Scan:
#   rtl_sdr_*       - the Android server uses rtl_tcp, DSD-FME only reads stdin
#   pa_devs/pulse_* - no PulseAudio / PortAudio on Android
#   dsd_ncurses_*   - no interactive terminal; no-op stubs replace the UI
list(FILTER DSD_SOURCES EXCLUDE REGEX
    "/(rtl_sdr_fm\\.cpp|rtl_sdr_tcp\\.c|pa_devs\\.c|pulse_devices\\.c|dsd_ncurses_handler\\.c|dsd_ncurses_menu\\.c|dsd_ncurses_printer\\.c)$")

file(GLOB MBE_SOURCES "${MBE_SRC}/*.c")

set(GIT_TAG "android-0.2.3")
configure_file("${DSD_SRC}/src/git_ver.c.in"
               "${CMAKE_CURRENT_BINARY_DIR}/git_ver.c" @ONLY)

add_executable(sdr_dsd_fme
    ${DSD_SOURCES}
    ${MBE_SOURCES}
    "${CMAKE_CURRENT_BINARY_DIR}/git_ver.c"
    "${STUBS}/pulse_stubs.c"
    "${STUBS}/ncurses_stubs.c"
    "${STUBS}/sndfile_shim.c"
)

target_include_directories(sdr_dsd_fme PRIVATE
    "${STUBS}/include"
    "${DSD_SRC}/include"
    "${DSD_SRC}/src"
    "${MBE_SRC}"
)

# Same defaults as the upstream DSD-FME CMakeLists.txt: ASCII aliases,
# NXDN Type-C and Type-D, colour logs disabled (plain stderr log lines).
target_compile_definitions(sdr_dsd_fme PRIVATE
    _GNU_SOURCE
    PRETTY_COLORS_LOGS
    ASCII_DECODE
    TYPE_C_DECODE
    TYPE_D_DECODE
)

target_compile_options(sdr_dsd_fme PRIVATE
    -O2
    -fPIE
    -Wno-unused-but-set-variable
    -Wno-unused-variable
    -Wno-unused-parameter
    -Wno-pointer-sign
    -Wno-misleading-indentation
    -Wno-parentheses
    -Wno-unused-value
    -Wno-return-type
    -Wno-tautological-compare
    -Wno-empty-body
    -Wno-unused-label
)

target_link_libraries(sdr_dsd_fme PRIVATE m)
target_link_options(sdr_dsd_fme PRIVATE -pie -Wl,--gc-sections -Wl,--build-id=none)
set_target_properties(sdr_dsd_fme PROPERTIES OUTPUT_NAME "sdr_dsd_fme")
