cmake_minimum_required(VERSION 3.16)
project(sdrscan_uhd_bridge LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

find_package(UHD REQUIRED)

add_executable(sdrscan-uhd-bridge main.cpp)
target_include_directories(sdrscan-uhd-bridge PRIVATE ${UHD_INCLUDE_DIRS})
target_link_libraries(sdrscan-uhd-bridge PRIVATE ${UHD_LIBRARIES})
if(WIN32)
    target_link_libraries(sdrscan-uhd-bridge PRIVATE ws2_32)
endif()
