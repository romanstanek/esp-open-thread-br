# Test-only observation after the different-partition, margin and stale
# partition checks. Keep the normal Nexus binary and SDK tree unchanged.
set(mle_source "${CMAKE_SOURCE_DIR}/src/core/thread/mle_ftd.cpp")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${mle_source}")
file(SHA256 "${mle_source}" mle_digest)
if(NOT mle_digest STREQUAL "ae089483063868cbcfa515b5f05d29b57e24d8f19aa7aa666c26e0e4138559cc")
    message(FATAL_ERROR "Review the MLE advertisement observer against this OpenThread revision")
endif()
file(READ "${mle_source}" mle_body)
string(REPLACE "#include \"mle.hpp\"" "#include \"thread/mle.hpp\"" mle_body "${mle_body}")
string(REPLACE "Error Mle::HandleAdvertisementOnFtd(" [=[
extern "C" void OpenBrLeaderSeen(const void *, const otExtAddress *, bool, bool);
Error Mle::HandleAdvertisementOnFtd(]=] mle_body "${mle_body}")
string(REPLACE "        if (hasRouteTlv &&\n            ComparePartitions(" [=[
        if (hasRouteTlv && IsLeader() && IsValidRloc16(aSourceAddress) && IsRouterRloc16(aSourceAddress))
        {
            Mac::ExtAddress source;
            source.SetFromIid(aRxInfo.mMessageInfo.GetPeerAddr().GetIid());
            const uint8_t sender = RouterIdFromRloc16(aSourceAddress);
            const uint8_t leader = aLeaderData.GetLeaderRouterId();
            OpenBrLeaderSeen(this, &source, sender == leader,
                             IsRouterIdValid(sender) && IsRouterIdValid(leader) &&
                             routeTlvData.IsAllocated(sender) && routeTlvData.IsAllocated(leader));
        }
        if (hasRouteTlv &&
            ComparePartitions(]=] mle_body "${mle_body}")
if(NOT mle_body MATCHES "OpenBrLeaderSeen\\(this")
    message(FATAL_ERROR "Missing leader observation point")
endif()
file(CONFIGURE OUTPUT "${CMAKE_BINARY_DIR}/manager_contact.cpp" CONTENT "@mle_body@" @ONLY)
