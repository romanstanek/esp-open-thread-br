# Require readiness through the first locally dispatched OMR advertisement.
# Retry policy evaluation so OpenThread constructs fresh options. Explicit
# shutdown and all subsequent advertisements retain their original paths.
function(openbr_first_ra source output)
    file(SHA256 "${source}" digest)
    if(NOT digest STREQUAL "a801d71d77e73128ad8cb2ab2e3a190f3a46033db4dfe59b6e6e85098cd10843")
        message(FATAL_ERROR "Review changed routing manager before gating the initial RA")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    file(READ "${source}" code)
    set(prev "${code}")
    string(REPLACE "#include \"routing_manager.hpp\"" "#include \"border_router/routing_manager.hpp\"" code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected routing_manager.hpp include in ${source}")
    endif()
    set(prev "${code}")
    string(REPLACE "namespace ot {" [=[extern "C" bool lab_initial_ra_ready(otInstance *aInstance);
extern "C" bool lab_initial_ra_unconfirmed(otInstance *aInstance);
extern "C" void lab_initial_ra_reset(otInstance *aInstance);
extern "C" void lab_initial_ra_defer(otInstance *, void (*)(otInstance *));

namespace ot {]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected namespace ot in ${source}")
    endif()
    set(prev "${code}")
    string(REPLACE "    SendRouterAdvertisement(kInvalidateAllPrevPrefixes);"
                   [=[    lab_initial_ra_reset(&GetInstance());
    SendRouterAdvertisement(kInvalidateAllPrevPrefixes);]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected kInvalidateAllPrevPrefixes send in ${source}")
    endif()
    set(prev "${code}")
    string(REPLACE "        SendRouterAdvertisement(kAdvPrefixesFromNetData);" [=[        if ((mTxRaInfo.mTxCount == 0 || lab_initial_ra_unconfirmed(&GetInstance())) &&
            !lab_initial_ra_ready(&GetInstance()))
        {
            // An earlier enqueue can be confirmed concurrently by TCP/IP.
            // Only a manager with no successful send may request acceleration.
            if (mTxRaInfo.mTxCount == 0)
            {
                lab_initial_ra_defer(&GetInstance(), [](otInstance *aInstance) {
                    static_cast<Instance *>(aInstance)->Get<RoutingManager>().ScheduleRoutingPolicyEvaluation(kImmediately);
                });
            }
            ScheduleRoutingPolicyEvaluation(kAfterRandomDelay);
            return;
        }
        SendRouterAdvertisement(kAdvPrefixesFromNetData);
        if (mTxRaInfo.mTxCount == 0)
        {
            ScheduleRoutingPolicyEvaluation(kAfterRandomDelay);
            return;
        }]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected kAdvPrefixesFromNetData send in ${source}")
    endif()
    # Preserve pre-send hashing for loopback. A refused first send has
    # no packet in flight, so exclude its hash from the lookup window.
    set(prev "${code}")
    string(REPLACE "    SuccessOrExit(error = Get<InfraIf>().Send(packet, Ip6::Address::GetLinkLocalAllNodesMulticast()));"
                   [=[    error = Get<InfraIf>().Send(packet, Ip6::Address::GetLinkLocalAllNodesMulticast());
    if (error != kErrorNone && aRaTxMode == kAdvPrefixesFromNetData && mTxRaInfo.mTxCount == 1)
    {
        mTxRaInfo.mTxCount = 0;
    }
    SuccessOrExit(error);]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected InfraIf::Send call in ${source}")
    endif()
    file(CONFIGURE OUTPUT "${output}" CONTENT "@code@" @ONLY)
endfunction()
