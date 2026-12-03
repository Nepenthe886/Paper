cmake_minimum_required(VERSION 3.22)
project(vjepa2_cpp LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "" FORCE)
endif()

# --- LibTorch (official zip or pip-wheel installation both work) -------------
find_package(Torch REQUIRED)
if(NOT TARGET Torch::Torch)
  if(TARGET torch)
    add_library(Torch::Torch ALIAS torch)
  endif()
endif()
if(NOT TARGET Torch::Torch)
  message(FATAL_ERROR "LibTorch cmake config found but no torch target was defined")
endif()

# the pip wheel ships a cxx11-ABI build; make sure we match it
add_compile_options(-D_GLIBCXX_USE_CXX11_ABI=1)
set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} ${TORCH_CXX_FLAGS}")

# --- optional system dependencies -------------------------------------------
find_package(OpenCV QUIET COMPONENTS core imgproc videoio)
find_package(ZLIB QUIET)
find_package(Threads REQUIRED)

# --- sources ----------------------------------------------------------------
file(GLOB_RECURSE VJEPA2_LIB_SOURCES CONFIGURE_DEPENDS
  "${CMAKE_CURRENT_SOURCE_DIR}/src/*.cpp")
list(FILTER VJEPA2_LIB_SOURCES EXCLUDE REGEX "/main_[^/]*\\.cpp$")

add_library(vjepa2_core STATIC ${VJEPA2_LIB_SOURCES})
target_include_directories(vjepa2_core PUBLIC
  "${CMAKE_CURRENT_SOURCE_DIR}/include"
  ${TORCH_INCLUDE_DIRS})
target_link_libraries(vjepa2_core PUBLIC Torch::Torch Threads::Threads)
if(OpenCV_FOUND)
  target_compile_definitions(vjepa2_core PUBLIC VJEPA2_HAVE_OPENCV=1)
  target_link_libraries(vjepa2_core PUBLIC ${OpenCV_LIBS})
endif()
if(ZLIB_FOUND)
  target_compile_definitions(vjepa2_core PUBLIC VJEPA2_HAVE_ZLIB=1)
  target_link_libraries(vjepa2_core PUBLIC ZLIB::ZLIB)
endif()

# --- executables ------------------------------------------------------------
add_executable(vjepa2_encode src/main_encode.cpp)
target_link_libraries(vjepa2_encode PRIVATE vjepa2_core)

add_executable(vjepa2_predict src/main_predict.cpp)
target_link_libraries(vjepa2_predict PRIVATE vjepa2_core)

add_executable(vjepa2_ac src/main_ac.cpp)
target_link_libraries(vjepa2_ac PRIVATE vjepa2_core)

add_executable(vjepa2_ops_test tests/test_ops.cpp)
target_link_libraries(vjepa2_ops_test PRIVATE vjepa2_core)

# --- runtime path (so binaries find libtorch*.so without LD_LIBRARY_PATH) ---
get_filename_component(_torch_lib_dir "${TORCH_INSTALL_PREFIX}/lib" ABSOLUTE)
set(CMAKE_BUILD_RPATH "${_torch_lib_dir}")
set(CMAKE_INSTALL_RPATH "${_torch_lib_dir}")

foreach(tgt vjepa2_encode vjepa2_predict vjepa2_ac vjepa2_ops_test)
  set_target_properties(${tgt} PROPERTIES
    BUILD_RPATH "${_torch_lib_dir}"
    INSTALL_RPATH "${_torch_lib_dir}")
  target_compile_options(${tgt} PRIVATE -O3)
endforeach()

message(STATUS "V-JEPA2 C++ | Torch: ${TORCH_INSTALL_PREFIX}")
message(STATUS "  OpenCV: ${OpenCV_FOUND} | ZLIB: ${ZLIB_FOUND} | sources: ${VJEPA2_LIB_SOURCES}")
