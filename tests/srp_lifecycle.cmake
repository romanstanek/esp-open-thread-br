include("${CMAKE_CURRENT_LIST_DIR}/ot_simulation.cmake")
cmake_language(DEFER CALL openbr_simulation openbr-lifecycle ot-test-srp_adv_proxy srp_lifecycle.cpp)
cmake_language(DEFER CALL openbr_simulation openbr-reverse-discovery ot-test-dnssd_discovery_proxy reverse_discovery.cpp)
# Diagnostics only: keep the trace complete up to a failed assertion. The
# pinned test sources, waits and assertions are untouched.
function(openbr_trace_flush)
    foreach(suite IN LISTS ARGN)
        target_sources(ot-test-${suite} PRIVATE "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/srp_trace_flush.cpp")
    endforeach()
endfunction()
cmake_language(DEFER CALL openbr_trace_flush srp_server srp_adv_proxy dnssd_discovery_proxy mdns dns_client)
cmake_language(DEFER CALL openbr_simulation openbr-startup ot-test-srp_adv_proxy srp_startup.cpp)

# Only the boundary probe can reschedule the private client timer.
function(openbr_startup_boundary)
    openbr_simulation(openbr-startup-boundary ot-test-srp_adv_proxy srp_startup.cpp)
    target_compile_options(openbr-startup-boundary PRIVATE -fno-access-control)
    target_compile_definitions(openbr-startup-boundary PRIVATE OPENBR_STARTUP_BOUNDARY=1)
endfunction()
cmake_language(DEFER CALL openbr_startup_boundary)
