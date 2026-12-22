# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

# ACT WAN Gateway — Standalone RTI Routing Service C++11 Processor Plugin.
#
#   cmake -S router -B router/build
#   cmake --build router/build -j4
#   bash router/run_tests.sh

cmake_minimum_required(VERSION 3.11)
project(act_wan_gateway LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 11)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
option(BUILD_SHARED_LIBS "Link the gateway against shared Connext libraries" ON)

if(NOT DEFINED CONNEXTDDS_DIR AND DEFINED ENV{NDDSHOME})
    set(CONNEXTDDS_DIR "$ENV{NDDSHOME}")
endif()
if(NOT CONNEXTDDS_DIR)
    message(FATAL_ERROR "Set NDDSHOME (or -DCONNEXTDDS_DIR=...) to your Connext install.")
endif()
list(APPEND CMAKE_MODULE_PATH "${CONNEXTDDS_DIR}/resource/cmake")

find_package(RTIConnextDDS "7.7.0" REQUIRED COMPONENTS core routing_service messaging_api)
if(NOT OPENSSL_ROOT_DIR AND NOT DEFINED ENV{OPENSSL_ROOT_DIR})
    file(GLOB bundled_openssl "${CONNEXTDDS_DIR}/third_party/openssl-*/${CONNEXTDDS_ARCH}/release")
    list(LENGTH bundled_openssl openssl_count)
    if(openssl_count EQUAL 1)
        set(OPENSSL_ROOT_DIR "${bundled_openssl}")
    endif()
endif()
find_package(OpenSSL REQUIRED COMPONENTS Crypto)
include(ConnextDdsCodegen)

connextdds_rtiddsgen_run(
    IDL_FILE "${CMAKE_CURRENT_SOURCE_DIR}/../example/datamodel/ActTypes.idl"
    OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/generated"
    LANG "C++11"
    VAR GatewayTypes
)

add_library(act_rs_types STATIC ${GatewayTypes_CXX11_GENERATED_SOURCES})
set_target_properties(act_rs_types PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_include_directories(act_rs_types PUBLIC "${CMAKE_CURRENT_BINARY_DIR}/generated")
target_link_libraries(act_rs_types PUBLIC RTIConnextDDS::cpp2_api)

add_library(act_rs_model STATIC
    src/GatewayModel.cxx
    src/core/WanCodec.cxx
    src/core/WanInterests.cxx)
set_target_properties(act_rs_model PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_include_directories(act_rs_model PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/src"
    "${CMAKE_CURRENT_BINARY_DIR}/generated")
target_link_libraries(act_rs_model PUBLIC act_rs_types PRIVATE OpenSSL::Crypto)

add_library(act_gateway_processor SHARED
    src/GatewayProcessor.cxx
    src/GatewayMonitor.cxx
    src/core/PresenceMonitor.cxx
    src/core/LinkStatsCollector.cxx)
target_link_libraries(act_gateway_processor PRIVATE
    act_rs_model RTIConnextDDS::routing_service_cpp2 RTIConnextDDS::messaging_cpp2_api)
if(UNIX AND NOT APPLE)
    set_property(TARGET act_gateway_processor APPEND_STRING PROPERTY LINK_FLAGS
        " -Wl,--no-undefined")
endif()

enable_testing()
add_executable(test_full_type_bindings tests/test_full_type_bindings.cxx)
target_link_libraries(test_full_type_bindings PRIVATE act_rs_model)
add_test(NAME full_type_bindings COMMAND test_full_type_bindings
    "${CMAKE_CURRENT_SOURCE_DIR}/tests/fixtures/full_type_bindings.xml"
    "${CMAKE_CURRENT_SOURCE_DIR}/../example/datamodel/gen/ActTypes.xml")
