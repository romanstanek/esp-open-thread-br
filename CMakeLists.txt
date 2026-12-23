cmake_minimum_required(VERSION 3.22)
set(LAB_BOARD "s3" CACHE STRING "Board profile in boards/")
set(profile "${CMAKE_CURRENT_SOURCE_DIR}/boards/${LAB_BOARD}.defaults")
if(NOT LAB_BOARD MATCHES "^[a-z0-9_-]+$" OR NOT EXISTS "${profile}")
    message(FATAL_ERROR "Unknown LAB_BOARD: ${LAB_BOARD}")
endif()
set(SDKCONFIG_DEFAULTS "sdkconfig.defaults;${profile}")
# Opt-in dual OTA slots with app rollback. Use tools/build.sh --ota, which
# keeps it in its own build directory (docs/ota-rollback.md).
option(LAB_FAST_NUD "Advertise 5 s neighbor reachability on an isolated LAN" OFF)
option(LAB_OTA "Dual OTA partition layout with app rollback" OFF)
option(LAB_SRP "Thread-local SRP server experiment" OFF)
option(LAB_SRP_MDNS "Experimental IPv6 Ethernet mDNS for opt-in SRP" OFF)
option(LAB_BBR "Experimental Thread listener observation alongside Ethernet MLD" OFF)
option(LAB_BTMF "Isolated Ethernet Backbone TMF experiment" OFF)
option(LAB_USB_RECOVERY "Isolated P4 USB RCP recovery experiment" OFF)
option(LAB_OTA_RECOVERY "Explicitly combine P4 USB RCP recovery with OTA rollback" OFF)
if(NOT LAB_OTA_RECOVERY MATCHES "^(ON|OFF)$")
    message(FATAL_ERROR "LAB_OTA_RECOVERY must be ON or OFF")
endif()
if(LAB_OTA_RECOVERY AND (NOT LAB_USB_RECOVERY OR NOT LAB_OTA))
    message(FATAL_ERROR "LAB_OTA_RECOVERY requires both LAB_USB_RECOVERY and LAB_OTA")
endif()
if(LAB_USB_RECOVERY AND (NOT LAB_BOARD STREQUAL "p4" OR (LAB_OTA AND NOT LAB_OTA_RECOVERY) OR LAB_FAST_NUD OR
                        LAB_SRP OR LAB_SRP_MDNS OR LAB_BBR OR LAB_BTMF))
    message(FATAL_ERROR "LAB_USB_RECOVERY requires the isolated P4 factory or explicit OTA recovery profile")
endif()
if(LAB_BTMF AND NOT LAB_BBR)
    message(FATAL_ERROR "LAB_BTMF requires LAB_BBR")
endif()
if(LAB_BBR AND NOT LAB_SRP_MDNS)
    message(FATAL_ERROR "LAB_BBR requires LAB_SRP_MDNS")
endif()
if(LAB_SRP_MDNS AND NOT LAB_SRP)
    message(FATAL_ERROR "LAB_SRP_MDNS requires LAB_SRP")
endif()
if(LAB_SRP AND LAB_OTA)
    message(FATAL_ERROR "Build the SRP experiment separately from OTA")
endif()
if(LAB_OTA)
    list(APPEND SDKCONFIG_DEFAULTS "sdkconfig.ota.defaults")
endif()
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
file(STRINGS "${profile}" board_target REGEX "^CONFIG_IDF_TARGET=")
if(NOT board_target STREQUAL "CONFIG_IDF_TARGET=\"${IDF_TARGET}\"")
    message(FATAL_ERROR "Target ${IDF_TARGET} does not match ${profile}")
endif()
if(LAB_BOARD STREQUAL "mp10")
    idf_build_set_property(DEPENDENCIES_LOCK "dependencies.mp10.lock")
elseif(NOT IDF_TARGET STREQUAL "esp32s3")
    idf_build_set_property(DEPENDENCIES_LOCK "dependencies.${IDF_TARGET}.lock")
endif()
set(COMPONENTS main)
if(LAB_OTA)
    # app_update provides otadata handling and the application rollback API.
    list(APPEND COMPONENTS app_update)
endif()
set(PROJECT_VER "0.1.0-lab")
project(open_br_ping)
if(LAB_BOARD STREQUAL "p4")
    if(NOT CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM OR CONFIG_OPENTHREAD_BORDER_ROUTER
       OR CONFIG_OPENTHREAD_RX_ON_WHEN_IDLE OR NOT CONFIG_ETHERNET_PHY_IP101
       OR NOT CONFIG_ESP32P4_SELECTS_REV_LESS_V3 OR LAB_FAST_NUD OR (LAB_BBR AND NOT LAB_BTMF)
       OR (LAB_SRP AND NOT LAB_SRP_MDNS))
        message(FATAL_ERROR "P4 requires the experimental pre-v3 USB Spinel/IP101 profile")
    endif()
elseif(CONFIG_OPENTHREAD_BORDER_ROUTER OR NOT CONFIG_OPENTHREAD_RADIO_SPINEL_UART)
    message(FATAL_ERROR "Requires UART Spinel with the ESP-IDF BR component disabled")
endif()
if(CONFIG_BOOTLOADER_APP_ANTI_ROLLBACK)
    message(FATAL_ERROR "Lab builds forbid eFuse anti-rollback")
endif()
if(NOT CONFIG_PARTITION_TABLE_CUSTOM OR NOT CONFIG_PARTITION_TABLE_MD5 OR
   NOT CONFIG_PARTITION_TABLE_OFFSET STREQUAL "0x8000")
    message(FATAL_ERROR "Lab builds require the custom partition table with MD5 at 0x8000")
endif()
if(LAB_OTA)
    if(NOT CONFIG_PARTITION_TABLE_CUSTOM_FILENAME STREQUAL "partitions-ota.csv" OR
       NOT CONFIG_BOOTLOADER_APP_ROLLBACK OR NOT CONFIG_BOOTLOADER_APP_ROLLBACK_CONFIRM_BY_APP OR
       CONFIG_BOOTLOADER_APP_ROLLBACK_CONFIRM_ON_STARTUP)
        message(FATAL_ERROR "LAB_OTA needs its own build directory. Use tools/build.sh --ota")
    endif()
elseif(NOT CONFIG_PARTITION_TABLE_CUSTOM_FILENAME STREQUAL "partitions.csv")
    message(FATAL_ERROR "Factory build has an OTA sdkconfig. Use tools/build.sh without --ota")
endif()

# Compile the upstream routing manager directly. IDF's BR switch also pulls
# in a vendor archive, so leave it off and supply the platform hooks here.
idf_component_get_property(ot_lib openthread COMPONENT_LIB)
# The pinned port owns a private RadioSpinel. Append a read-only accessor
# in its translation unit without modifying the ESP-IDF checkout.
set(spinel_metrics "
#include \"${CMAKE_CURRENT_SOURCE_DIR}/main/spinel_metrics.h\"
extern \"C\" void lab_spinel_metrics(struct lab_spinel_metrics *out)
{
    const auto &metrics = s_radio.GetRadioSpinelMetrics();
    out->timeout = metrics.mRcpTimeoutCount;
    out->reset = metrics.mRcpUnexpectedResetCount;
    out->restore = metrics.mRcpRestorationCount;
    out->parse = metrics.mSpinelParseErrorCount;
}
")
if(LAB_BOARD STREQUAL "mp10")
    include(boards/mp10.cmake)
else()
    set(port "$ENV{IDF_PATH}/components/openthread/src/port/esp_openthread_radio_spinel.cpp")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${port}")
    file(READ "${port}" adapter)
    set(output "${CMAKE_BINARY_DIR}/esp_openthread_radio_spinel.cpp")
    file(CONFIGURE OUTPUT "${output}" CONTENT "@adapter@\n@spinel_metrics@" @ONLY)
    get_target_property(sources ${ot_lib} SOURCES)
    set(port_sources "${sources}")
    list(FILTER port_sources INCLUDE REGEX "(^|/)esp_openthread_radio_spinel[.]cpp$")
    list(LENGTH port_sources port_count)
    if(NOT port_count EQUAL 1)
        message(FATAL_ERROR "Expected exactly one ESP-IDF Spinel adapter source")
    endif()
    list(REMOVE_ITEM sources "${port_sources}")
    set_property(TARGET ${ot_lib} PROPERTY SOURCES "${sources}")
    target_sources(${ot_lib} PRIVATE "${output}")
endif()
set(br_dir "$ENV{IDF_PATH}/components/openthread/openthread/src/core/border_router")
file(GLOB br_sources CONFIGURE_DEPENDS "${br_dir}/*.cpp")
target_sources(${ot_lib} PRIVATE ${br_sources} "${CMAKE_CURRENT_SOURCE_DIR}/main/election.cpp")
target_compile_definitions(${ot_lib} PUBLIC OPENTHREAD_CONFIG_BORDER_ROUTING_ENABLE=1)

if(LAB_SRP)
    # All users of the OpenThread instance must agree on the core layout.
    target_compile_definitions(${ot_lib} PUBLIC OPENTHREAD_CONFIG_SRP_SERVER_ENABLE=1
        OPENTHREAD_CONFIG_DNSSD_SERVER_ENABLE=1)
endif()

if(LAB_SRP_MDNS)
    include(boards/split_browse.cmake)
    openbr_install_split_browse(${ot_lib})
    # Resolve link-local mDNS peers without putting revocable packets into
    # the stack's untagged ND queue. Only the mDNS profile needs this shim.
    idf_component_get_property(lwip_lib lwip COMPONENT_LIB)
    get_target_property(lwip_sources ${lwip_lib} SOURCES)
    set(nd_sources "${lwip_sources}")
    list(FILTER nd_sources INCLUDE REGEX "(^|/)core/ipv6/nd6[.]c$")
    list(LENGTH nd_sources nd_count)
    if(NOT nd_count EQUAL 1)
        message(FATAL_ERROR "Expected one pinned lwIP ND6 implementation")
    endif()
    list(REMOVE_ITEM lwip_sources "${nd_sources}")
    set_property(TARGET ${lwip_lib} PROPERTY SOURCES "${lwip_sources}")
    target_sources(${lwip_lib} PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/main/mdns_nd6.c")
    target_include_directories(${lwip_lib} PRIVATE "$ENV{IDF_PATH}/components/lwip/lwip/src/core/ipv6")
    target_compile_definitions(${ot_lib} PUBLIC
        OPENTHREAD_CONFIG_MULTICAST_DNS_ENABLE=1
        OPENTHREAD_CONFIG_MULTICAST_DNS_PUBLIC_API_ENABLE=1
        OPENTHREAD_CONFIG_MULTICAST_DNS_AUTO_ENABLE_ON_INFRA_IF=0
        OPENTHREAD_CONFIG_DNSSD_DISCOVERY_PROXY_ENABLE=1
        OPENTHREAD_CONFIG_SRP_SERVER_ADVERTISING_PROXY_ENABLE=1)
endif()

if(LAB_BBR)
    target_compile_definitions(${ot_lib} PUBLIC OPENTHREAD_CONFIG_BACKBONE_ROUTER_ENABLE=1)
endif()

if(LAB_BTMF)
    include(boards/btmf.cmake)
endif()

if(LAB_USB_RECOVERY)
    # A stalled console must not block the transport's USB callbacks or
    # its independent watchdog on the last log call before esp_restart.
    # Preserve the pinned source, event ring and lab usb counters.
    idf_component_get_property(usb_transport esp_thread_usb_rcp COMPONENT_LIB)
    target_compile_definitions(${usb_transport} PRIVATE LOG_LOCAL_LEVEL=0)
endif()

if(LAB_OTA)
    # IDF logs after invalidating the trial and before calling esp_restart.
    # Keep that write out of the reset path even when stdout is locked.
    idf_component_get_property(update_lib app_update COMPONENT_LIB)
    set_property(SOURCE "$ENV{IDF_PATH}/components/app_update/esp_ota_ops.c"
        TARGET_DIRECTORY ${update_lib} APPEND PROPERTY COMPILE_DEFINITIONS LOG_LOCAL_LEVEL=0)
endif()
