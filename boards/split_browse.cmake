# Scope the change to the native mDNS experiment and the corresponding
# Nexus target. Do not modify the installed SDK or the Server class layout.
function(openbr_split_browse source output)
    file(SHA256 "${source}" digest)
    if(NOT digest STREQUAL "e21733eacfcce8208ceb066b3629cb7822a551602cdb7d88c74c6a40fd6efe64")
        message(FATAL_ERROR "Review changed OpenThread DNS-SD source before adapting browse")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    file(READ "${source}" code)
    string(REPLACE "#include \"dnssd_server.hpp\"" "#include \"net/dnssd_server.hpp\"\n#include <openthread/mdns.h>" code "${code}")
    string(REPLACE "RegisterLogModule(\"DnssdServer\");"
        "RegisterLogModule(\"DnssdServer\");\n#include \"split_browse.h\"" code "${code}")
    string(REPLACE "    switch (response.ResolveBySrp())"
        "    #include \"split_begin.h\"\n    switch (response.ResolveBySrp())" code "${code}")
    string(REPLACE "    response.SetResponseCode(aResponseCode);"
        "    #include \"split_finish.h\"\n    response.SetResponseCode(aResponseCode);" code "${code}")
    string(REPLACE "    VerifyOrExit(!mMessage.IsNull());"
        "    VerifyOrExit(!mMessage.IsNull());\n    #include \"split_send.h\"" code "${code}")
    string(REPLACE "        mDiscoveryProxy.Resolve(*query, info);"
        "        #include \"split_direct.h\"\n        mDiscoveryProxy.Resolve(*query, info);" code "${code}")
    # A later application handler owns neither a collector nor a query
    # handed back to the native proxy. CancelAction clears mAction.
    string(REPLACE "    mDiscoveryProxy.CancelAction(aQuery, aInfo);"
        "    const bool nativeAction = aInfo.mAction != kNoAction;\n    mDiscoveryProxy.CancelAction(aQuery, aInfo);" code "${code}")
    string(REPLACE "        if (canAnswer)"
        "        if (canAnswer && info.mAction == kNoAction && !SplitOwns(query))" code "${code}")
    string(REPLACE "if (mQueryUnsubscribe.IsSet())"
        "if (mQueryUnsubscribe.IsSet() && !nativeAction && !SplitOwns(aQuery))" code "${code}")
    file(CONFIGURE OUTPUT "${output}" CONTENT "@code@" @ONLY)
endfunction()

function(openbr_install_split_browse lib)
    set(source "$ENV{IDF_PATH}/components/openthread/openthread/src/core/net/dnssd_server.cpp")
    set(output "${CMAKE_BINARY_DIR}/split_dnssd.cpp")
    openbr_split_browse("${source}" "${output}")
    get_target_property(sources ${lib} SOURCES)
    set(matches "${sources}")
    list(FILTER matches INCLUDE REGEX "(^|/)dnssd_server[.]cpp$")
    list(LENGTH matches count)
    if(NOT count EQUAL 1)
        message(FATAL_ERROR "Expected exactly one DNS-SD responder")
    endif()
    list(REMOVE_ITEM sources ${matches})
    set_property(TARGET ${lib} PROPERTY SOURCES "${sources}")
    target_sources(${lib} PRIVATE "${output}")
    target_include_directories(${lib} PRIVATE "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/../main")
endfunction()
