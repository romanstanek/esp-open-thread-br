# Only included by the host simulation. Reuse the pinned unit test's
# compile and link settings without modifying its sources or assertions.
function(openbr_simulation target base source)
    add_executable(${target} "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/${source}")
    target_include_directories(${target} PRIVATE "${CMAKE_SOURCE_DIR}/tests/unit")
    foreach(prop INCLUDE_DIRECTORIES COMPILE_OPTIONS COMPILE_DEFINITIONS LINK_LIBRARIES)
        get_target_property(items ${base} ${prop})
        if(items)
            set_property(TARGET ${target} APPEND PROPERTY ${prop} "${items}")
        endif()
    endforeach()
endfunction()
cmake_language(DEFER CALL openbr_simulation openbr-lifecycle ot-test-srp_adv_proxy srp_lifecycle.cpp)
cmake_language(DEFER CALL openbr_simulation openbr-reverse-discovery ot-test-dnssd_discovery_proxy reverse_discovery.cpp)
