# Share the same firmware and lwIP objects across the single-instance and Nexus simulations.
function(openbr_group_lan)
    set(tests "${CMAKE_CURRENT_FUNCTION_LIST_DIR}")
    set(lwip "$ENV{IDF_PATH}/components/lwip/lwip")
    set(core "${lwip}/src/core")
    add_library(group_lan OBJECT "${tests}/group.c" "${lwip}/src/netif/ethernet.c" "${core}/ipv6/ethip6.c")
    foreach(src btmf bbr_observer forward nd group group_tx listener_exchange listener_snapshot listeners mld policy thread_listeners)
        target_sources(group_lan PRIVATE "${tests}/../main/${src}.c")
    endforeach()
    target_include_directories(group_lan PRIVATE "${tests}/lwip" "${tests}/mdns_lwip" "${tests}/../main"
        "${CMAKE_SOURCE_DIR}/include" "${lwip}/src/include" "${lwip}/contrib/ports/unix/port/include")
    target_compile_options(group_lan PRIVATE -UNDEBUG)
    target_compile_definitions(group_lan PRIVATE OPENTHREAD_CONFIG_BACKBONE_ROUTER_ENABLE=1
        GROUP_STACK=1 LAB_BTMF=1 LAB_BBR=1 LAB_MLD=1 LWIP_ETHERNET=1)
    foreach(src init def ip inet_chksum mem memp netif pbuf stats udp ipv6/ip6 ipv6/ip6_addr
                ipv6/nd6 ipv6/icmp6 ipv6/mld6)
        target_sources(group_lan PRIVATE "${core}/${src}.c")
    endforeach()
endfunction()
