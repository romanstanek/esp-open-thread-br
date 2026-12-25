# Test-only overrides in separate binaries for notifier recovery and MLE observation.
include("${CMAKE_CURRENT_LIST_DIR}/../tests/return_path.cmake")
if(OPENBR_WEIGHT_BOARD_TIMERS)
    include("${CMAKE_CURRENT_LIST_DIR}/weight-timers.cmake")
endif()
set(source "${CMAKE_SOURCE_DIR}/src/core/thread/network_data_notifier.cpp")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
file(SHA256 "${source}" digest)
if(NOT digest STREQUAL "5cc556a7866d13153f00f5776792447914a88490919d0682770c689496ba1b2f")
    message(FATAL_ERROR "Review changed OpenThread Network Data notifier before testing recovery")
endif()
set(coap "${CMAKE_SOURCE_DIR}/src/core/coap/coap.cpp")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${coap}")
file(SHA256 "${coap}" digest)
if(NOT digest STREQUAL "696c41c8e48b19e42bef220a9771b911799439cc51b070ebf557026a069948e1")
    message(FATAL_ERROR "Review changed CoAP transaction abort behavior before testing recovery")
endif()
file(READ "${source}" notifier)
string(REPLACE "#include \"network_data_notifier.hpp\"" "#include \"thread/network_data_notifier.hpp\"" notifier "${notifier}")

# The destination is the Leader ALOC. Record the leader at submission
# (not lower-level CoAP retransmissions) for the Nexus gateway. The notifier
# permits one pending request. Exclude child cleanup and unrelated TMF.
string(REPLACE "Notifier::Notifier(Instance &aInstance)" [=[
static Notifier *gateway;
static uint32_t sentPartition;
static uint16_t sentLeader, formerLeader;
static bool pendingData;

extern "C" void WeightTrialGateway(Notifier *owner, uint16_t leader)
{
    gateway = owner;
    formerLeader = leader;
    pendingData = false;
}

Notifier::Notifier(Instance &aInstance)]=] notifier "${notifier}")
string(REPLACE "    LogInfo(\"Sent %s\", UriToString<kUriServerData>());" [=[
    if (this == gateway)
    {
        pendingData   = aNetworkData != nullptr;
        sentPartition = Get<Mle::Mle>().GetLeaderData().GetPartitionId();
        sentLeader    = Get<Mle::Mle>().GetLeaderRloc16();
    }
    LogInfo("Sent %s", UriToString<kUriServerData>());]=] notifier "${notifier}")
string(REPLACE "    if (aEvents.ContainsAny(kEventThreadNetdataChanged | kEventThreadRoleChanged | kEventThreadChildRemoved))" [=[
    auto &mle = Get<Mle::Mle>();
    if (this == gateway && pendingData && sentLeader == formerLeader && mWaitingForResponse && mle.IsLeader() &&
        aEvents.Contains(kEventThreadRoleChanged) && aEvents.Contains(kEventThreadPartitionIdChanged) &&
        mle.GetLeaderData().GetPartitionId() != sentPartition && mle.GetLeaderRloc16() != sentLeader)
    {
        // Abort invokes HandleCoapResponse synchronously. That callback
        // clears the wait and resynchronizes the current local data.
        const uint16_t previous = sentLeader;
        if (Get<Tmf::Agent>().AbortTransaction(HandleCoapResponse, this) == kErrorNone)
            printf("notifier aborted former=%04x current=%04x\n", previous, mle.GetLeaderRloc16());
    }

    if (aEvents.ContainsAny(kEventThreadNetdataChanged | kEventThreadRoleChanged | kEventThreadChildRemoved))]=] notifier "${notifier}")
file(CONFIGURE OUTPUT "${CMAKE_BINARY_DIR}/weight_notifier.cpp" CONTENT "@notifier@" @ONLY)

include("${CMAKE_CURRENT_LIST_DIR}/../tests/manager_contact.cmake")

function(openbr_weight_recovery)
    set(root "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/..")
    foreach(target openbr-manager-loss openbr-manager-recovery openbr-manager-wire openbr-manager-wire-recovery openbr-manager-wire-contact)
        add_executable(${target} "${root}/tests/manager_loss.cpp" "${root}/main/election.cpp")
        target_link_libraries(${target} PRIVATE ot-nexus-platform)
        target_include_directories(${target} PRIVATE "${CMAKE_SOURCE_DIR}/tests/nexus")
        if(target MATCHES "recovery$")
            target_sources(${target} PRIVATE "${CMAKE_BINARY_DIR}/weight_notifier.cpp")
            target_compile_definitions(${target} PRIVATE OPENBR_WEIGHT_RECOVERY=1)
        endif()
        if(target MATCHES "wire-contact$")
            target_sources(${target} PRIVATE "${CMAKE_BINARY_DIR}/manager_contact.cpp")
            target_compile_definitions(${target} PRIVATE OPENBR_CONTACT=1)
        endif()
        if(target MATCHES "manager-wire")
            target_compile_definitions(${target} PRIVATE OPENBR_WEIGHT_WIRE=1)
            target_link_libraries(${target} PRIVATE openbr-weight-lwip)
        endif()
    endforeach()
    set(lwip "${CMAKE_SOURCE_DIR}/../../lwip/lwip")
    add_library(openbr-weight-lwip STATIC "${root}/tests/weight_wire.c" "${root}/main/forward.c"
        "${root}/main/policy.c" "${root}/main/nd.c" "${lwip}/src/netif/ethernet.c")
    foreach(unit init def ip inet_chksum mem memp netif pbuf stats udp
                 ipv6/ip6 ipv6/ip6_addr ipv6/nd6 ipv6/icmp6 ipv6/mld6)
        target_sources(openbr-weight-lwip PRIVATE "${lwip}/src/core/${unit}.c")
    endforeach()
    target_include_directories(openbr-weight-lwip PRIVATE "${root}/tests/lwip" "${root}/main"
        "${lwip}/src/include" "${lwip}/contrib/ports/unix/port/include")
    target_compile_options(openbr-weight-lwip PRIVATE -UNDEBUG)
    add_executable(openbr-wire-checks "${root}/tests/weight_wire_checks.c")
    target_link_libraries(openbr-wire-checks PRIVATE openbr-weight-lwip)
    target_compile_options(openbr-wire-checks PRIVATE -UNDEBUG)
    foreach(mode register recovery restart policy policy-stock policy-last policy-expired policy-wire)
        set(target "openbr-weight-${mode}")
        add_executable(${target} "${root}/tests/return_path.cpp")
        if(mode STREQUAL "register")
            target_compile_definitions(${target} PRIVATE OPENBR_WEIGHT_REGISTER=1)
        elseif(NOT mode STREQUAL "policy-stock")
            target_sources(${target} PRIVATE "${CMAKE_BINARY_DIR}/weight_notifier.cpp")
            target_compile_definitions(${target} PRIVATE OPENBR_WEIGHT_RECOVERY=1)
        endif()
        if(mode STREQUAL "policy-last")
            target_compile_definitions(${target} PRIVATE OPENBR_PREFIX_DELAY=4900)
        elseif(mode STREQUAL "policy-expired")
            target_compile_definitions(${target} PRIVATE OPENBR_PREFIX_DELAY=5000)
        endif()
        if(mode STREQUAL "policy-wire")
            target_compile_definitions(${target} PRIVATE OPENBR_WEIGHT_WIRE=1)
            target_link_libraries(${target} PRIVATE openbr-weight-lwip)
        endif()
        if(mode MATCHES "^policy")
            target_sources(${target} PRIVATE "${root}/main/election.cpp")
            target_compile_definitions(${target} PRIVATE OPENBR_WEIGHT_POLICY=1)
        endif()
        if(mode STREQUAL "restart")
            target_sources(${target} PRIVATE "${root}/main/election.cpp")
            target_compile_definitions(${target} PRIVATE OPENBR_WEIGHT_RESTART=1)
        endif()
        target_link_libraries(${target} PRIVATE ot-nexus-platform)
        target_include_directories(${target} PRIVATE "${CMAKE_SOURCE_DIR}/tests/nexus")
    endforeach()
endfunction()
cmake_language(DEFER CALL openbr_weight_recovery)
