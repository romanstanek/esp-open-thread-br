# Instrument only a separate Nexus executable. Keep the stock run as a control.
function(relay_source unit digest)
    set(source "${CMAKE_SOURCE_DIR}/src/core/thread/${unit}.cpp")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    file(SHA256 "${source}" actual)
    if(NOT actual STREQUAL digest)
        message(FATAL_ERROR "Review relay observation points in ${unit}.cpp")
    endif()
    file(READ "${source}" code)
    string(REPLACE "#include \"mesh_forwarder.hpp\"" "#include \"thread/mesh_forwarder.hpp\"" code "${code}")
    string(REPLACE "RegisterLogModule(\"MeshForwarder\");"
        "RegisterLogModule(\"MeshForwarder\");\n#include \"relay_trace.hpp\"" code "${code}")
    if(unit STREQUAL "mesh_forwarder_ftd")
        set(resolve "ResolveRoutingLoops(neighborMacSource.GetShort(), aRxInfo.GetDstAddr().GetShort());")
        string(REPLACE "${resolve}" [=[const uint16_t prior = Get<RouterTable>().GetNextHop(meshHeader.GetDestination());
        ResolveRoutingLoops(neighborMacSource.GetShort(), aRxInfo.GetDstAddr().GetShort());
        const uint16_t resolved = Get<RouterTable>().GetNextHop(meshHeader.GetDestination());]=] code "${code}")
        set(check "SuccessOrExit(error = CheckReachabilityToSendIcmpError(aRxInfo));")
        string(REPLACE "${check}" [=[
        error = CheckReachabilityToSendIcmpError(aRxInfo);
        const uint16_t echoId = !aRxInfo.mParsedIp6Headers ? 0 :
            RelayTrace::Receive(aRxInfo.mIp6Headers, Get<Mle::Mle>().GetRloc16(), neighborMacSource.GetShort(),
                                meshHeader.GetDestination(), prior, resolved, error);
        SuccessOrExit(error);]=] code "${code}")
        set(log "LogMessage(kMessageReceive, *messagePtr, kErrorNone, &neighborMacSource);")
        string(REPLACE "${log}" "RelayTrace::Queue(*messagePtr, echoId, Get<Mle::Mle>().GetRloc16());\n        ${log}" code "${code}")
    else()
        set(log "LogMessage(aAction, aMessage, aError, aMacDest);")
        string(REPLACE "${log}" "RelayTrace::Done(aMessage, aError, aMacDest);\n    ${log}" code "${code}")
    endif()
    set(output "${CMAKE_BINARY_DIR}/relay_${unit}.cpp")
    file(CONFIGURE OUTPUT "${output}" CONTENT "@code@" @ONLY)
    target_sources(openbr-relay-trace PRIVATE "${output}")
endfunction()
add_executable(openbr-relay-trace "${CMAKE_CURRENT_LIST_DIR}/return_path.cpp")
target_link_libraries(openbr-relay-trace PRIVATE ot-nexus-platform)
target_include_directories(openbr-relay-trace PRIVATE "${CMAKE_SOURCE_DIR}/tests/nexus" "${CMAKE_CURRENT_LIST_DIR}")
relay_source(mesh_forwarder 379206509064f5959a64c163c245c57a95ceb52627865391490e211a69d4ba6f)
relay_source(mesh_forwarder_ftd 873ac83c2f8b3a7c60ed2253c7fda38e50afd05bc66858d44e79acb7dff8b8a5)
