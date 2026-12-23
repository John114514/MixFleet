cmake_minimum_required(VERSION 3.22)
project(mixfleet_ffmpeg_bridge)

add_library(mixfleet_ffmpeg_bridge SHARED ffmpeg_bridge.cpp)
find_library(LOG_LIB log)
target_link_libraries(mixfleet_ffmpeg_bridge ${LOG_LIB})
