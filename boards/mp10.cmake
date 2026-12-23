# TI 1.4-2.1 lacks scheduled RX. Only the always-listening FTD can omit
# that requirement. Keep TX timing and Spinel compatibility checks intact.
if(NOT CONFIG_ETHERNET_SPI_DEV0_CH390 OR CONFIG_OPENTHREAD_RX_ON_WHEN_IDLE
   OR NOT CONFIG_OPENTHREAD_FTD OR CONFIG_OPENTHREAD_CSL_ENABLE)
    message(FATAL_ERROR "MP10 requires CH390 and a full router without CSL or RX-on-idle offload")
endif()
set(port "$ENV{IDF_PATH}/components/openthread/src/port/esp_openthread_radio_spinel.cpp")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${port}")
file(READ "${port}" adapter)
set(rx "OT_RADIO_CAPS_RECEIVE_TIMING    |")
string(REGEX MATCHALL "OT_RADIO_CAPS_RECEIVE_TIMING" matches "${adapter}")
if(NOT matches STREQUAL "OT_RADIO_CAPS_RECEIVE_TIMING" OR NOT adapter MATCHES "OT_RADIO_CAPS_TRANSMIT_TIMING")
    message(FATAL_ERROR "Review changed ESP-IDF Spinel capabilities for MP10")
endif()
string(REPLACE "${rx}" "" adapted "${adapter}")
if(adapted STREQUAL adapter)
    message(FATAL_ERROR "Expected ESP-IDF RX timing requirement")
endif()
set(output "${CMAKE_BINARY_DIR}/mp10_radio_spinel.cpp")
# Keep the upstream source literal. Substituting the variable once avoids
# interpreting @tokens@ inside the copied C++ as configuration variables.
file(CONFIGURE OUTPUT "${output}" CONTENT "@adapted@
#if OPENTHREAD_CONFIG_MAC_CSL_RECEIVER_ENABLE
#error MP10 cannot schedule CSL receive windows
#endif
@spinel_metrics@
" @ONLY)
get_target_property(sources ${ot_lib} SOURCES)
set(port_pattern "(^|/)esp_openthread_radio_spinel[.]cpp$")
set(port_sources "${sources}")
list(FILTER port_sources INCLUDE REGEX "${port_pattern}")
list(LENGTH port_sources port_count)
if(NOT port_count EQUAL 1)
    message(FATAL_ERROR "MP10 expects exactly one ESP-IDF Spinel adapter source")
endif()
list(FILTER sources EXCLUDE REGEX "${port_pattern}")
set_property(TARGET ${ot_lib} PROPERTY SOURCES "${sources}")
target_sources(${ot_lib} PRIVATE "${output}")
