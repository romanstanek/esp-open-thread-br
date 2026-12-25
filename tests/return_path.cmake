if(OPENBR_RADIO_ONLY)
    set(config "${CMAKE_SOURCE_DIR}/tests/nexus/openthread-core-nexus-config.h")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${config}")
    file(READ "${config}" content)
    foreach(flag RADIO_LINK_TREL_ENABLE TREL_MANAGE_DNSSD_ENABLE TREL_USE_HEAP_ENABLE)
        set(define "#define OPENTHREAD_CONFIG_${flag}")
        if(NOT content MATCHES "${define} 1")
            message(FATAL_ERROR "Review Nexus configuration for ${flag}")
        endif()
        string(REPLACE "${define} 1" "${define} 0" content "${content}")
    endforeach()
    file(CONFIGURE OUTPUT "${CMAKE_BINARY_DIR}/nexus-radio.h" CONTENT "@content@" @ONLY)
endif()

include("${CMAKE_CURRENT_LIST_DIR}/group_lan.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/../boards/btmf_udp.cmake")
function(openbr_return_path)
    if(OPENBR_RADIO_ONLY)
        include("${CMAKE_CURRENT_FUNCTION_LIST_DIR}/nexus_radio.cmake")
    endif()
    include("${CMAKE_CURRENT_FUNCTION_LIST_DIR}/relay_trace.cmake")
    add_executable(openbr-return-path "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/return_path.cpp")
    target_link_libraries(openbr-return-path PRIVATE ot-nexus-platform)
    target_include_directories(openbr-return-path PRIVATE "${CMAKE_SOURCE_DIR}/tests/nexus")

    if(OT_PING_SENDER)
        add_executable(openbr-echo-metrics "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/echo_metrics.cpp")
        target_link_libraries(openbr-echo-metrics PRIVATE ot-nexus-platform)
        target_include_directories(openbr-echo-metrics PRIVATE "${CMAKE_SOURCE_DIR}/tests/nexus")
    endif()

    add_executable(openbr-renumber "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/renumber.cpp")
    target_link_libraries(openbr-renumber PRIVATE ot-nexus-platform)
    target_include_directories(openbr-renumber PRIVATE "${CMAKE_SOURCE_DIR}/tests/nexus")

    include("${CMAKE_CURRENT_FUNCTION_LIST_DIR}/../boards/split_browse.cmake")
    set(split "${CMAKE_BINARY_DIR}/split_dnssd.cpp")
    openbr_split_browse("${CMAKE_SOURCE_DIR}/src/core/net/dnssd_server.cpp" "${split}")
    set(cache_source "${CMAKE_BINARY_DIR}/split_mdns.cpp")
    openbr_split_mdns("${CMAKE_SOURCE_DIR}/src/core/net/mdns.cpp" "${cache_source}")
    add_executable(openbr-srp-stock "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/srp_split.cpp")
    target_compile_definitions(openbr-srp-stock PRIVATE STOCK_DNSSD=1)
    target_link_libraries(openbr-srp-stock PRIVATE ot-nexus-platform)
    target_include_directories(openbr-srp-stock PRIVATE "${CMAKE_SOURCE_DIR}/tests/nexus")
    add_executable(openbr-srp-split "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/srp_split.cpp" "${split}" "${cache_source}")
    target_link_libraries(openbr-srp-split PRIVATE ot-nexus-platform)
    target_include_directories(openbr-srp-split PRIVATE "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/../main" "${CMAKE_SOURCE_DIR}/tests/nexus")
    include("${CMAKE_CURRENT_FUNCTION_LIST_DIR}/discovered_transit.cmake")
    openbr_discovered_transit()
    target_link_libraries(openbr-renumber PRIVATE discovered_a discovered_b)
    if(OPENBR_RADIO_ONLY)
        include("${CMAKE_CURRENT_FUNCTION_LIST_DIR}/../boards/first_ra.cmake")
        set(policy "${CMAKE_BINARY_DIR}/first_ra.cpp")
        openbr_first_ra("${CMAKE_SOURCE_DIR}/src/core/border_router/routing_manager.cpp" "${policy}")
        # Inject platform refusal or loss after enqueue only in Nexus.
        file(READ "${policy}" code)
        string(REPLACE "namespace ot {" [=[extern "C" bool lab_test_ra_fail(otInstance *);
extern "C" bool lab_test_ra_drop(otInstance *);
extern "C" void lab_test_ra_defer(otInstance *, void *, void (*)(void *));

namespace ot {]=] code "${code}")
        string(REPLACE "error = Get<InfraIf>().Send(packet,"
                       "error = lab_test_ra_fail(&GetInstance()) ? kErrorNoBufs : lab_test_ra_drop(&GetInstance()) ? kErrorNone : Get<InfraIf>().Send(packet,"
                       code "${code}")
        # A simulation-only callback can ask the same manager to reevaluate
        # after route installation. Keep its normal delayed retry as fallback.
        string(REPLACE "!lab_initial_ra_ready(&GetInstance()))\n        {"
               [=[!lab_initial_ra_ready(&GetInstance()))
        {
            lab_test_ra_defer(&GetInstance(), this, [](void *aContext) {
                static_cast<RoutingManager *>(aContext)->ScheduleRoutingPolicyEvaluation(kImmediately);
            });]=] code "${code}")
        if(NOT code MATCHES "lab_test_ra_defer\\(&GetInstance")
            message(FATAL_ERROR "Missing first advertisement retry hook")
        endif()
        set(manager "${CMAKE_BINARY_DIR}/test_first_ra.cpp")
        file(CONFIGURE OUTPUT "${manager}" CONTENT "@code@" @ONLY)
        add_executable(openbr-stop-path "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/stop_path.cpp" "${manager}")
        target_link_libraries(openbr-stop-path PRIVATE ot-nexus-platform discovered_a discovered_b)
        target_include_directories(openbr-stop-path PRIVATE "${CMAKE_SOURCE_DIR}/tests/nexus")
    endif()
    add_executable(openbr-srp-handoff "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/srp_handoff.cpp")
    target_link_libraries(openbr-srp-handoff PRIVATE ot-nexus-platform discovered_a discovered_b)
    target_include_directories(openbr-srp-handoff PRIVATE "${CMAKE_SOURCE_DIR}/tests/nexus")

    set(source "${CMAKE_SOURCE_DIR}/src/core/net/udp6.cpp")
    set(output "${CMAKE_BINARY_DIR}/btmf_udp6.cpp")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    openbr_btmf_udp("${source}" "${output}")
    openbr_group_lan()
    target_compile_definitions(group_lan PRIVATE GROUP_NEXUS=1)
    add_executable(openbr-mlr "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/mlr.cpp" "${output}" $<TARGET_OBJECTS:group_lan>)
    target_sources(openbr-mlr PRIVATE "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/mlr_udp.cpp")
    target_link_libraries(openbr-mlr PRIVATE ot-nexus-platform)
    target_include_directories(openbr-mlr PRIVATE "${CMAKE_SOURCE_DIR}/tests/nexus")
    # Nexus also exports its own backbone UDP symbols. Bind the adapted
    # dispatcher to the firmware implementation only in this executable.
    foreach(op Socket Close Bind BindToNetif Connect Send JoinMulticastGroup LeaveMulticastGroup)
        target_compile_definitions(group_lan PRIVATE "otPlatUdp${op}=openbrUdp${op}")
        set_property(SOURCE "${output}" APPEND PROPERTY COMPILE_DEFINITIONS "otPlatUdp${op}=meshUdp${op}")
    endforeach()
endfunction()
cmake_language(DEFER CALL openbr_return_path)
