idf_component_register(SRCS "main.c" "restore.c" "boot.c" "health.c" "storage.c" "forward.c" "policy.c" "infra.c" "nd.c"
         "srp.c" "srp_mdns.c" "mdns_lwip.c" "listeners.c" "mld.c" "bbr_observer.c" "thread_listeners.c"
         "listener_snapshot.c" "listener_exchange.c" "btmf.c" "group.c" "group_tx.c"
    PRIV_REQUIRES esp_app_format esp_timer console openthread esp_netif esp_eth esp_event nvs_flash mbedtls lwip vfs)

if(CONFIG_OPENTHREAD_RADIO_SPINEL_UART)
    idf_component_get_property(ot_dir openthread COMPONENT_DIR)
    target_include_directories(${COMPONENT_LIB} PRIVATE "${ot_dir}/openthread/src")
endif()

if(LAB_USB_RECOVERY)
    target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_USB_RECOVERY=1)
    target_sources(${COMPONENT_LIB} PRIVATE "usb_notice.cpp")
    idf_component_get_property(ot_dir openthread COMPONENT_DIR)
    target_include_directories(${COMPONENT_LIB} PRIVATE "${ot_dir}/private_include"
        "${ot_dir}/openthread/src" "${ot_dir}/openthread/src/core" "${ot_dir}/openthread/src/include")
endif()

if(LAB_DIAG)
    # Bench recorders: the packet trace commands, lab echoqueue and lab fragtimeouts.
    target_sources(${COMPONENT_LIB} PRIVATE "echo_queue.c" "frag_timeouts.c")
    target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_DIAG=1)
endif()

if(LAB_OTA)
    target_sources(${COMPONENT_LIB} PRIVATE "trial.c")
    target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_OTA=1)
    idf_component_optional_requires(PRIVATE app_update)
endif()

# Catch upstream CLI control changes even between two lab worker polls.
# Host simulations link the real OpenThread API and leave this off.
target_compile_definitions(${COMPONENT_LIB} PRIVATE LAB_SRP_INTERPOSE=1)
target_link_options(${COMPONENT_LIB} INTERFACE
    "-Wl,--wrap=otSrpServerSetEnabled" "-Wl,--wrap=otSrpServerSetAutoEnableMode"
    "-Wl,--wrap=otMdnsSetAutoEnableMode")
