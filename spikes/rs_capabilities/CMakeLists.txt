cmake_minimum_required(VERSION 3.16)
project(spike_rs_auto_topic_route LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 14)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

set(CONNEXTDDS_DIR "$ENV{NDDSHOME}" CACHE PATH "RTI Connext DDS installation root")
list(APPEND CMAKE_MODULE_PATH "${CONNEXTDDS_DIR}/resource/cmake")
find_package(RTIConnextDDS "7.7.0" REQUIRED COMPONENTS core routing_service)

add_library(spike_auto_processor SHARED AutoProcessor.cxx)
target_link_libraries(spike_auto_processor PRIVATE
    RTIConnextDDS::cpp2_api
    RTIConnextDDS::routing_service_cpp2
)

add_library(pulse SHARED Pulse.cxx)
target_link_libraries(pulse PRIVATE RTIConnextDDS::routing_service_cpp2)
