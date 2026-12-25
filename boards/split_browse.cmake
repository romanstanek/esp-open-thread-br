# Scope the change to the native mDNS experiment and the corresponding
# Nexus target. Do not modify the installed SDK or the Server class layout.
function(_openbr_replace var match replacement label)
    set(prev "${${var}}")
    string(REPLACE "${match}" "${replacement}" updated "${prev}")
    if(updated STREQUAL prev)
        message(FATAL_ERROR "Expected ${label} in patched OpenThread source")
    endif()
    set(${var} "${updated}" PARENT_SCOPE)
endfunction()

function(openbr_split_browse source output)
    file(SHA256 "${source}" digest)
    if(NOT digest STREQUAL "e21733eacfcce8208ceb066b3629cb7822a551602cdb7d88c74c6a40fd6efe64")
        message(FATAL_ERROR "Review changed OpenThread DNS-SD source before adapting browse")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    file(READ "${source}" code)
    _openbr_replace(code "#include \"dnssd_server.hpp\"" "#include \"net/dnssd_server.hpp\"\n#include <openthread/mdns.h>" "dnssd_server.hpp include")
    _openbr_replace(code "RegisterLogModule(\"DnssdServer\");"
        "RegisterLogModule(\"DnssdServer\");\n#include \"split_browse.h\"" "DnssdServer log module")
    _openbr_replace(code "    switch (response.ResolveBySrp())"
        "    #include \"split_begin.h\"\n    switch (response.ResolveBySrp())" "ResolveBySrp switch")
    _openbr_replace(code "    response.SetResponseCode(aResponseCode);"
        "    #include \"split_finish.h\"\n    response.SetResponseCode(aResponseCode);" "SetResponseCode call")
    _openbr_replace(code "    VerifyOrExit(!mMessage.IsNull());"
        "    VerifyOrExit(!mMessage.IsNull());\n    #include \"split_send.h\"" "VerifyOrExit(!mMessage.IsNull())")
    _openbr_replace(code "        mDiscoveryProxy.Resolve(*query, info);"
        "        #include \"split_direct.h\"\n        mDiscoveryProxy.Resolve(*query, info);" "DiscoveryProxy::Resolve call")
    # A later application handler owns neither a collector nor a query
    # handed back to the native proxy. CancelAction clears mAction.
    _openbr_replace(code "    mDiscoveryProxy.CancelAction(aQuery, aInfo);"
        "    const bool nativeAction = aInfo.mAction != kNoAction;\n    mDiscoveryProxy.CancelAction(aQuery, aInfo);" "DiscoveryProxy::CancelAction call")
    _openbr_replace(code "        if (canAnswer)"
        "        if (canAnswer && info.mAction == kNoAction && !SplitOwns(query))" "canAnswer branch")
    _openbr_replace(code "if (mQueryUnsubscribe.IsSet())"
        "if (mQueryUnsubscribe.IsSet() && !nativeAction && !SplitOwns(aQuery))" "mQueryUnsubscribe branch")
    file(CONFIGURE OUTPUT "${output}" CONTENT "@code@" @ONLY)
endfunction()

function(openbr_install_split_browse lib)
    set(net "$ENV{IDF_PATH}/components/openthread/openthread/src/core/net")
    openbr_split_browse("${net}/dnssd_server.cpp" "${CMAKE_BINARY_DIR}/split_dnssd.cpp")
    openbr_split_mdns("${net}/mdns.cpp" "${CMAKE_BINARY_DIR}/split_mdns.cpp")
    get_target_property(sources ${lib} SOURCES)
    foreach(unit IN ITEMS dnssd_server mdns)
        set(matches "${sources}")
        list(FILTER matches INCLUDE REGEX "(^|/)${unit}[.]cpp$")
        list(LENGTH matches count)
        if(NOT count EQUAL 1)
            message(FATAL_ERROR "Expected exactly one OpenThread ${unit}.cpp")
        endif()
        list(REMOVE_ITEM sources ${matches})
    endforeach()
    set_property(TARGET ${lib} PROPERTY SOURCES "${sources}")
    target_sources(${lib} PRIVATE "${CMAKE_BINARY_DIR}/split_dnssd.cpp" "${CMAKE_BINARY_DIR}/split_mdns.cpp")
    target_include_directories(${lib} PRIVATE "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/../main")
endfunction()

# Keep the SDK untouched. New subscribers otherwise receive the original
# lifetime even after a record has spent most of that time in the LAN cache.
function(openbr_split_mdns source output)
    file(SHA256 "${source}" digest)
    if(NOT digest STREQUAL "c5f53895c12bde43823ef327a45d9fdc590b933c5edd99b6a9762445022fc4cd")
        message(FATAL_ERROR "Review changed OpenThread mDNS cache before adapting TTL replay")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    file(READ "${source}" code)
    _openbr_replace(code "#include \"mdns.hpp\"" "#include \"net/mdns.hpp\"" "mdns.hpp include")

    # Do not change ConvertTo: live notifications and explicit withdrawals
    # still carry their original TTL. Zero means withdrawal, so round a live
    # final fraction up to one second. Skip records awaiting timer dispatch.
    foreach(kind IN ITEMS Browse Srv Txt)
        if(kind STREQUAL "Browse")
            set(method "ReportResultsTo")
            set(indent "            ")
            set(record "ptrEntry.mRecord")
            set(start "    for (const PtrEntry &ptrEntry : mPtrEntries)\n    {\n        if (${record}.IsPresent())")
            set(convert "ptrEntry.ConvertTo(result, *this);")
        else()
            set(method "ReportResultTo")
            set(indent "        ")
            set(record "mRecord")
            set(start "    if (mRecord.IsPresent())")
            set(convert "ConvertTo(result);")
        endif()
        set(signature "void Core::${kind}Cache::${method}(ResultCallback &aCallback) const\n{\n")
        string(REPLACE "${record}.IsPresent()" "${record}.IsPresent() && !${record}.ShouldExpire(now)" live "${start}")
        _openbr_replace(code "${signature}${start}" "${signature}    const TimeMilli now = TimerMilli::GetNow();\n${live}" "${kind}Cache::${method}")
        set(callback "${indent}aCallback.Invoke(GetInstance(), result);")
        # SrvCache and TxtCache share the same ConvertTo/Invoke sequence, so
        # the Srv iteration updates both occurrences in a single pass.
        if(NOT kind STREQUAL "Txt")
            _openbr_replace(code "${convert}\n${callback}"
                "${convert}\n${indent}result.mTtl = Max<uint32_t>(1, ${record}.GetRemainingTtl(now));\n${callback}" "${kind}Cache TTL update")
        endif()
    endforeach()

    # Address results can mix records learned at different times. Use one
    # timestamp for counting and filling the array, including on live updates.
    _openbr_replace(code "uint16_t addrCount = 0;" "const TimeMilli now = TimerMilli::GetNow();\n    uint16_t addrCount = 0;" "addrCount declaration")
    _openbr_replace(code "entry.mRecord.IsPresent()" "(entry.mRecord.IsPresent() && !entry.mRecord.ShouldExpire(now))" "address IsPresent check")
    _openbr_replace(code "addr->mTtl     = entry.mRecord.GetTtl();" "addr->mTtl     = Max<uint32_t>(1, entry.mRecord.GetRemainingTtl(now));" "address TTL assignment")
    file(CONFIGURE OUTPUT "${output}" CONTENT "@code@" @ONLY)
endfunction()
