# Wait for lwIP before the first policy RA attempt and its SRP enable step.
# Retry policy evaluation so OpenThread constructs fresh options. Explicit
# shutdown and all subsequent advertisements retain their original paths.
function(openbr_first_ra source output)
    file(SHA256 "${source}" digest)
    if(NOT digest STREQUAL "a801d71d77e73128ad8cb2ab2e3a190f3a46033db4dfe59b6e6e85098cd10843")
        message(FATAL_ERROR "Review changed routing manager before gating the initial RA")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    file(READ "${source}" code)
    string(REPLACE "#include \"routing_manager.hpp\"" "#include \"border_router/routing_manager.hpp\"" code "${code}")
    string(REPLACE "namespace ot {" [=[extern "C" bool lab_initial_ra_ready(otInstance *aInstance);

namespace ot {]=] code "${code}")
    string(REPLACE "        SendRouterAdvertisement(kAdvPrefixesFromNetData);" [=[        if (mTxRaInfo.mTxCount == 0 && !lab_initial_ra_ready(&GetInstance()))
        {
            ScheduleRoutingPolicyEvaluation(kAfterRandomDelay);
            return;
        }
        SendRouterAdvertisement(kAdvPrefixesFromNetData);]=] code "${code}")
    file(CONFIGURE OUTPUT "${output}" CONTENT "@code@" @ONLY)
endfunction()
