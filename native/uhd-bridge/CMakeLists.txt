cmake_minimum_required(VERSION 3.16)
project(sdrscan_uhd_bridge LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

find_package(UHD QUIET)
if(UHD_FOUND)
    set(SDRSCAN_UHD_INCLUDE_DIRS ${UHD_INCLUDE_DIRS})
    set(SDRSCAN_UHD_LIBRARIES ${UHD_LIBRARIES})
else()
    # The official Ettus Windows installer ships headers + uhd.lib without a
    # CMake package config, so fall back to UHD_ROOT/include and UHD_ROOT/lib.
    set(UHD_ROOT "" CACHE PATH "Path to a UHD installation (contains include/ and lib/)")
    find_path(SDRSCAN_UHD_INCLUDE_DIR uhd/usrp/multi_usrp.hpp
        HINTS "${UHD_ROOT}" "${UHD_DIR}" "$ENV{UHD_DIR}"
        PATH_SUFFIXES include)
    find_library(SDRSCAN_UHD_LIBRARY NAMES uhd libuhd
        HINTS "${UHD_ROOT}" "${UHD_DIR}" "$ENV{UHD_DIR}"
        PATH_SUFFIXES lib lib64)
    if(NOT SDRSCAN_UHD_INCLUDE_DIR OR NOT SDRSCAN_UHD_LIBRARY)
        message(FATAL_ERROR "UHD not found: set UHD_ROOT to a UHD installation (include/ + lib/)")
    endif()
    set(SDRSCAN_UHD_INCLUDE_DIRS ${SDRSCAN_UHD_INCLUDE_DIR})
    set(SDRSCAN_UHD_LIBRARIES ${SDRSCAN_UHD_LIBRARY})
endif()

set(BOOST_ROOT "" CACHE PATH "Path to Boost headers (contains boost/)")
find_path(SDRSCAN_BOOST_INCLUDE_DIR boost/core/noncopyable.hpp
    HINTS "${BOOST_ROOT}" "$ENV{BOOST_ROOT}" "$ENV{BOOST_DIR}"
    PATH_SUFFIXES include)
if(NOT SDRSCAN_BOOST_INCLUDE_DIR)
    message(FATAL_ERROR "Boost headers not found: set BOOST_ROOT or pass -DBOOST_ROOT=<path>")
endif()

add_executable(sdrscan-uhd-bridge main.cpp)
target_include_directories(sdrscan-uhd-bridge PRIVATE
    ${SDRSCAN_UHD_INCLUDE_DIRS} ${SDRSCAN_BOOST_INCLUDE_DIR})
target_link_libraries(sdrscan-uhd-bridge PRIVATE ${SDRSCAN_UHD_LIBRARIES})
if(WIN32)
    target_link_libraries(sdrscan-uhd-bridge PRIVATE ws2_32)
endif()

# In-process shared library used by the Rust server (loaded via libloading).
add_library(sdrscan-uhd SHARED main.cpp)
target_compile_definitions(sdrscan-uhd PRIVATE SDRSCAN_UHD_LIBRARY)
target_include_directories(sdrscan-uhd PRIVATE
    ${SDRSCAN_UHD_INCLUDE_DIRS} ${SDRSCAN_BOOST_INCLUDE_DIR})
target_link_libraries(sdrscan-uhd PRIVATE ${SDRSCAN_UHD_LIBRARIES})
if(WIN32)
    target_link_libraries(sdrscan-uhd PRIVATE ws2_32)
else()
    set_target_properties(sdrscan-uhd PROPERTIES PREFIX "")
endif()
