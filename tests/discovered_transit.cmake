function(openbr_discovered_transit)
    set(tests "${CMAKE_CURRENT_FUNCTION_LIST_DIR}")
    set(lwip "$ENV{IDF_PATH}/components/lwip/lwip")
    set(core "${lwip}/src/core")
    add_library(discovered_lan OBJECT "${tests}/discovered_transit.c"
        "${tests}/../main/forward.c" "${tests}/../main/policy.c" "${tests}/../main/nd.c"
        "${lwip}/src/netif/ethernet.c")
    target_include_directories(discovered_lan PRIVATE "${tests}/lwip" "${tests}/../main"
        "${lwip}/src/include" "${lwip}/contrib/ports/unix/port/include")
    target_compile_options(discovered_lan PRIVATE -UNDEBUG)
    foreach(src init def ip inet_chksum mem memp netif pbuf stats udp ipv6/ip6 ipv6/ip6_addr
                ipv6/nd6 ipv6/icmp6 ipv6/mld6)
        target_sources(discovered_lan PRIVATE "${core}/${src}.c")
    endforeach()
endfunction()
