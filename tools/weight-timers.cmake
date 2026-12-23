# Apply the ESP-IDF FTD address-query timers only to the separate Nexus
# board-timer build, after return_path.cmake generates its radio-only config.
if(NOT OPENBR_WEIGHT_BOARD_TIMERS)
    return()
endif()

function(openbr_weight_board_timers)
    set(header "${CMAKE_BINARY_DIR}/nexus-radio.h")
    if(NOT OPENBR_RADIO_ONLY OR NOT OT_PROJECT_CONFIG STREQUAL "${CMAKE_BINARY_DIR}/board-timers.h" OR
       CMAKE_BINARY_DIR STREQUAL CMAKE_SOURCE_DIR OR IS_SYMLINK "${header}" OR IS_SYMLINK "${OT_PROJECT_CONFIG}")
        message(FATAL_ERROR "Board timers require an isolated radio-only Nexus project config")
    endif()
    file(SHA256 "${header}" digest)
    if(NOT digest STREQUAL "447bef08ef26c9ab1a5b198d96e392466252bf1b22765f302bbb489e74fb92df")
        message(FATAL_ERROR "Review changed Nexus radio config before overriding address-query timers")
    endif()

    file(READ "${header}" content)
    set(prefix "#define OPENTHREAD_CONFIG_TMF_ADDRESS_QUERY_")
    string(REPLACE "${prefix}TIMEOUT 6" "${prefix}TIMEOUT 3" content "${content}")
    string(REPLACE "${prefix}INITIAL_RETRY_DELAY 4" "${prefix}INITIAL_RETRY_DELAY 15" content "${content}")
    # The 120-second maximum and every other setting must remain unchanged.
    string(SHA256 digest "${content}")
    if(NOT digest STREQUAL "a65860fcd9f6be26ba498dd918b2605eab2006ccb8889bc1a036f6ff96bcc5a5")
        message(FATAL_ERROR "Unexpected Nexus board-timer config")
    endif()
    file(CONFIGURE OUTPUT "${OT_PROJECT_CONFIG}" CONTENT "@content@" @ONLY)
endfunction()
openbr_weight_board_timers()
