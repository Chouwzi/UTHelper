# The Flutter tooling requires that developers have CMake 3.10 or later
# installed. You should not increase this version, as doing so will cause
# the plugin to fail to compile for some customers of the plugin.
cmake_minimum_required(VERSION 3.14)

# Project-level configuration.
set(PROJECT_NAME "flet_uth_quiz")
project(${PROJECT_NAME} LANGUAGES CXX)

# This value is used when generating builds using this plugin, so it must
# not be changed.
set(PLUGIN_NAME "flet_uth_quiz_plugin")

add_library(${PLUGIN_NAME} SHARED
  "include/flet_uth_quiz/flet_uth_quiz_plugin_c_api.h"
  "flet_uth_quiz_plugin_c_api.cpp"
  "flet_uth_quiz_plugin.h"
  "flet_uth_quiz_plugin.cpp"
  "windows_frame_hit_test.h"
)

apply_standard_settings(${PLUGIN_NAME})

set_target_properties(${PLUGIN_NAME} PROPERTIES
  CXX_VISIBILITY_PRESET hidden)
target_compile_definitions(${PLUGIN_NAME} PRIVATE FLUTTER_PLUGIN_IMPL NOMINMAX)

target_include_directories(${PLUGIN_NAME} INTERFACE
  "${CMAKE_CURRENT_SOURCE_DIR}/include")
target_link_libraries(${PLUGIN_NAME} PRIVATE
  flutter
  flutter_wrapper_plugin
  comctl32
  dwmapi
  user32
)

# List of absolute paths to libraries that should be bundled with the plugin.
set(flet_uth_quiz_bundled_libraries
  ""
  PARENT_SCOPE
)
