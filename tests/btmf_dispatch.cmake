include("${CMAKE_CURRENT_LIST_DIR}/ot_simulation.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/../boards/btmf_udp.cmake")

function(openbr_dispatch)
    openbr_simulation(openbr-btmf-dispatch ot-test-multicast_listeners_table btmf_dispatch.cpp)
    set(source "${CMAKE_SOURCE_DIR}/src/core/net/udp6.cpp")
    set(output "${CMAKE_BINARY_DIR}/btmf_udp6.cpp")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    openbr_btmf_udp("${source}" "${output}")
    # Resolve the UDP symbols here before the linker searches libopenthread-ftd.a.
    target_sources(openbr-btmf-dispatch PRIVATE "${output}")

    openbr_simulation(openbr-btmf-stack ot-test-multicast_listeners_table btmf_stack.cpp)
    set(tests "${CMAKE_CURRENT_FUNCTION_LIST_DIR}")
    set(lwip "$ENV{IDF_PATH}/components/lwip/lwip")
    set(core "${lwip}/src/core")
    add_library(btmf_lan OBJECT "${tests}/btmf_stack.c" "${tests}/../main/btmf.c")
    target_include_directories(btmf_lan PRIVATE "${tests}/mdns_lwip" "${tests}/../main"
        "${CMAKE_SOURCE_DIR}/include" "${lwip}/src/include" "${lwip}/contrib/ports/unix/port/include")
    target_compile_options(btmf_lan PRIVATE -UNDEBUG)
    target_compile_definitions(btmf_lan PRIVATE OPENTHREAD_CONFIG_BACKBONE_ROUTER_ENABLE=1
        otThreadGetDeviceRole=fixture_role)
    openbr_simulation(openbr-group-stack ot-test-multicast_listeners_table group_stack.cpp)
    add_library(group_lan OBJECT "${tests}/group.c" "${lwip}/src/netif/ethernet.c" "${core}/ipv6/ethip6.c")
    foreach(src btmf bbr_observer forward group group_tx listener_exchange listener_snapshot listeners mld policy thread_listeners)
        target_sources(group_lan PRIVATE "${tests}/../main/${src}.c")
    endforeach()
    target_include_directories(group_lan PRIVATE "${tests}/lwip" "${tests}/mdns_lwip" "${tests}/../main"
        "${CMAKE_SOURCE_DIR}/include" "${lwip}/src/include" "${lwip}/contrib/ports/unix/port/include")
    target_compile_options(group_lan PRIVATE -UNDEBUG)
    target_compile_definitions(group_lan PRIVATE OPENTHREAD_CONFIG_BACKBONE_ROUTER_ENABLE=1
        GROUP_STACK=1 LAB_BTMF=1 LAB_BBR=1 LAB_MLD=1 LWIP_ETHERNET=1)
    target_sources(openbr-group-stack PRIVATE "${output}" $<TARGET_OBJECTS:group_lan>)
    foreach(src init def ip inet_chksum mem memp netif pbuf stats udp ipv6/ip6 ipv6/ip6_addr
                ipv6/nd6 ipv6/icmp6 ipv6/mld6)
        target_sources(btmf_lan PRIVATE "${core}/${src}.c")
        target_sources(group_lan PRIVATE "${core}/${src}.c")
    endforeach()
    target_sources(openbr-btmf-stack PRIVATE "${output}" $<TARGET_OBJECTS:btmf_lan>)
endfunction()
cmake_language(DEFER CALL openbr_dispatch)
