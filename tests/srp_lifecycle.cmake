# Only included by the host simulation. Reuse the pinned unit test's
# compile and link settings without modifying its sources or assertions.
function(openbr_lifecycle)
    set(base ot-test-srp_adv_proxy)
    add_executable(openbr-lifecycle "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/srp_lifecycle.cpp")
    target_include_directories(openbr-lifecycle PRIVATE "${CMAKE_SOURCE_DIR}/tests/unit")
    foreach(prop INCLUDE_DIRECTORIES COMPILE_OPTIONS COMPILE_DEFINITIONS LINK_LIBRARIES)
        get_target_property(items ${base} ${prop})
        if(items)
            set_property(TARGET openbr-lifecycle APPEND PROPERTY ${prop} "${items}")
        endif()
    endforeach()
endfunction()
cmake_language(DEFER CALL openbr_lifecycle)
