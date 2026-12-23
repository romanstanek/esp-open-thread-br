function(openbr_discovered_transit)
    set(tests "${CMAKE_CURRENT_FUNCTION_LIST_DIR}")
    set(lwip "$ENV{IDF_PATH}/components/lwip/lwip")
    set(core "${lwip}/src/core")
    add_library(discovered_lan OBJECT
        "${tests}/../main/forward.c" "${tests}/../main/policy.c" "${tests}/../main/nd.c"
        "${lwip}/src/netif/ethernet.c")
    set_target_properties(discovered_lan PROPERTIES POSITION_INDEPENDENT_CODE ON)
    target_include_directories(discovered_lan PUBLIC "${tests}/lwip" "${tests}/../main"
        "${lwip}/src/include" "${lwip}/contrib/ports/unix/port/include")
    # Propagate hidden visibility to the C wrapper as well. Otherwise ELF
    # symbol interposition can bind both routers to the first lwIP instance.
    target_compile_options(discovered_lan PUBLIC -UNDEBUG -fvisibility=hidden)
    foreach(src init def ip inet_chksum mem memp netif pbuf stats udp ipv6/ip6 ipv6/ip6_addr
                ipv6/nd6 ipv6/icmp6 ipv6/mld6)
        target_sources(discovered_lan PRIVATE "${core}/${src}.c")
    endforeach()
    foreach(router discovered_a discovered_b)
        add_library(${router} SHARED "${tests}/discovered_transit.c")
        target_compile_definitions(${router} PRIVATE DISCOVERED_API=${router})
        target_link_libraries(${router} PRIVATE discovered_lan)
    endforeach()
endfunction()
