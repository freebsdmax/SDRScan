cmake_minimum_required(VERSION 3.20)
project(sdrusb C)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)

if(NOT DEFINED RTL_SRC)
    set(RTL_SRC "${CMAKE_CURRENT_SOURCE_DIR}/../src/rtl-sdr")
endif()
if(NOT DEFINED LIBUSB_SRC)
    set(LIBUSB_SRC "${CMAKE_CURRENT_SOURCE_DIR}/../src/libusb-1.0.27")
endif()
if(NOT DEFINED HACKRF_SRC)
    set(HACKRF_SRC "${CMAKE_CURRENT_SOURCE_DIR}/../src/hackrf")
endif()

set(LIBUSB_SOURCES
    "${LIBUSB_SRC}/libusb/core.c"
    "${LIBUSB_SRC}/libusb/descriptor.c"
    "${LIBUSB_SRC}/libusb/hotplug.c"
    "${LIBUSB_SRC}/libusb/io.c"
    "${LIBUSB_SRC}/libusb/strerror.c"
    "${LIBUSB_SRC}/libusb/sync.c"
    "${LIBUSB_SRC}/libusb/os/events_posix.c"
    "${LIBUSB_SRC}/libusb/os/threads_posix.c"
    "${LIBUSB_SRC}/libusb/os/linux_usbfs.c"
    "${LIBUSB_SRC}/libusb/os/linux_netlink.c"
)

add_library(usb_static STATIC ${LIBUSB_SOURCES})
set_target_properties(usb_static PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_include_directories(usb_static PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${LIBUSB_SRC}/libusb"
)
target_compile_definitions(usb_static PRIVATE _GNU_SOURCE)

set(RTLSDR_SOURCES
    "${RTL_SRC}/src/librtlsdr.c"
    "${RTL_SRC}/src/tuner_e4k.c"
    "${RTL_SRC}/src/tuner_fc0012.c"
    "${RTL_SRC}/src/tuner_fc0013.c"
    "${RTL_SRC}/src/tuner_fc2580.c"
    "${RTL_SRC}/src/tuner_r82xx.c"
)

add_library(rtlsdr_core STATIC ${RTLSDR_SOURCES})
set_target_properties(rtlsdr_core PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_compile_definitions(rtlsdr_core PRIVATE rtlsdr_STATIC _GNU_SOURCE DETACH_KERNEL_DRIVER=1)
target_include_directories(rtlsdr_core PUBLIC "${RTL_SRC}/include" "${LIBUSB_SRC}/libusb")

# ---------------------------------------------------------------- JNI library
add_library(sdrusb SHARED jni_bridge.c native_stream.c)
set_target_properties(sdrusb PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_compile_definitions(sdrusb PRIVATE _GNU_SOURCE)
target_link_libraries(sdrusb rtlsdr_core usb_static log m)
target_link_options(sdrusb PRIVATE "-Wl,--build-id=none")

# ------------------------------------------- rtl_tcp executable (variant A)
add_executable(sdr_rtl_tcp
    "${RTL_SRC}/src/rtl_tcp.c"
    "${RTL_SRC}/src/convenience/convenience.c"
)
set_target_properties(sdr_rtl_tcp PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_compile_definitions(sdr_rtl_tcp PRIVATE rtlsdr_STATIC _GNU_SOURCE)
target_link_libraries(sdr_rtl_tcp rtlsdr_core usb_static log m)
target_link_options(sdr_rtl_tcp PRIVATE "-Wl,--build-id=none")
set_target_properties(sdr_rtl_tcp PROPERTIES OUTPUT_NAME "sdr_rtl_tcp")

# ------------------------------- Fobos ctypes libusb (in-process Python)
# Built with a private FOBOS_USB_FD env var so it never clashes with the
# librtlsdr/native helpers that consume TERMUX_USB_FD in the same process.
add_library(fobosusb SHARED ${LIBUSB_SOURCES})
set_target_properties(fobosusb PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_include_directories(fobosusb PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${LIBUSB_SRC}/libusb"
)
target_compile_definitions(fobosusb PRIVATE _GNU_SOURCE SDRSCAN_FOBOS_USB_LIB=1)
target_link_libraries(fobosusb PRIVATE log m)
target_link_options(fobosusb PRIVATE "-Wl,--build-id=none")

# ------------------------------- HackRF ctypes libusb (in-process Python)
# libhackrf compiled against the same private libusb build, using a separate
# HACKRF_USB_FD env var so HackRF and Fobos can coexist on one Android device.
add_library(hackrfusb SHARED ${LIBUSB_SOURCES} "${HACKRF_SRC}/hackrf.c")
set_target_properties(hackrfusb PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_include_directories(hackrfusb PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${LIBUSB_SRC}/libusb"
    "${HACKRF_SRC}"
)
target_compile_definitions(hackrfusb PRIVATE _GNU_SOURCE SDRSCAN_HACKRF_USB_LIB=1 LIBRARY_VERSION="2026.01.3" LIBRARY_RELEASE="2026.01.3")
target_link_libraries(hackrfusb PRIVATE log m)
target_link_options(hackrfusb PRIVATE "-Wl,--build-id=none")
