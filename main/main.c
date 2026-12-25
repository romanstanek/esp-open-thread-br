#include <stdio.h>
#include <inttypes.h>
#include <stdatomic.h>
#include "boot.h"
#include "restore.h"
#include "health.h"
#ifdef LAB_SRP
#include "srp.h"
#ifdef LAB_SRP_MDNS
#include "mdns_lwip.h"
#include "srp_mdns.h"
#define SRP_HELP " | srp on/off/status | srp mdns on/require/follow/off | mld on/off/status"
#else
#define SRP_HELP " | srp on/off/status"
#endif
#else
#define SRP_HELP ""
#endif
#ifdef LAB_OTA
#include "trial.h"
#define OTA_HELP " | ota"
#else
#define OTA_HELP ""
#endif
#include "lwip/tcpip.h"
#include "lwip/sockets.h"
#include <string.h>
#include <stdlib.h>

#include "esp_app_desc.h"
#include "esp_console.h"
#include "esp_eth.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_netif_net_stack.h"
#include "esp_openthread.h"
#include "esp_openthread_lock.h"
#include "esp_openthread_netif_glue.h"
#include "esp_vfs_eventfd.h"
#include "ethernet_init.h"
#include "hal/gpio_types.h"
#include "storage.h"
#include "openthread/thread.h"
#include "openthread/link.h"
#include "openthread/platform/radio.h"

#include "forward.h"
#include "infra.h"
#include "policy.h"

#ifdef LAB_BTMF
#include "btmf.h"
#include "echo_queue.h"
#include "frag_timeouts.h"
#include "group.h"
#include "group_tx.h"
#define BTMF_HELP " | btmf on/off/status | echoqueue | fragtimeouts | group [standby] ADDRESS PORT [HOST]/off/status"
#else
#define BTMF_HELP ""
#endif

#define TAG "open_br"

#if CONFIG_OPENTHREAD_RADIO_SPINEL_UART
#include "driver/usb_serial_jtag.h"
#include "esp_openthread_spinel.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/task.h"
#include "lib/platform/exit_code.h"
#include "uart_fault.h"

static uint64_t uart_boot_id;
#endif

#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
#include "esp_random.h"
#include "usb_status.h"
static uint64_t usb_boot_id;

#ifdef LAB_USB_RECOVERY
#include "esp_openthread_spinel.h"
#include "esp_openthread_platform.h"
#include "esp_timer.h"
#include "usb_notice.h"
#include "freertos/task.h"
#include "usb_recovery.h"
#include "usb_watch.h"
#include "usb_exit.h"

static _Atomic(enum lab_usb_stage) usb_stage = LAB_USB_WAIT_CDC;
static bool usb_startup_query; // Spinel owner only

static esp_err_t lab_usb_tx(const void *buf, size_t length)
{
    return lab_usb_tx_guard(buf, length, atomic_load(&usb_quarantined),
                            atomic_load(&usb_stage) == LAB_USB_WAIT_OT ? &usb_startup_query : NULL);
}

static esp_err_t lab_usb_receive(void *buf, size_t length, size_t *received)
{
    esp_err_t err = lab_usb_rx(buf, length, received);
    return lab_usb_rx_result(err, atomic_load(&usb_stage) == LAB_USB_WAIT_OT && usb_startup_query);
}

static void usb_update(esp_openthread_mainloop_context_t *loop)
{
    // Preserve shorter OT deadlines. CDC normally wakes select directly.
    if (loop->timeout.tv_sec >= 1) {
        loop->timeout.tv_sec = 1;
        loop->timeout.tv_usec = 0;
    }
}

static esp_err_t usb_process(otInstance *instance, const esp_openthread_mainloop_context_t *loop)
{
    (void)loop;
    lab_usb_owner(instance);
    return ESP_OK;
}

static void usb_watch(void *arg)
{
    (void)arg;
    for (;;) {
        lab_usb_supervisor_step(atomic_load(&usb_stage));
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}
#endif
#define USB_HELP " | usb [timing]"
#else
#define USB_HELP ""
_Static_assert(CONFIG_ETHERNET_SPI_HOST >= 1 &&
               CONFIG_ETHERNET_SPI_HOST < CONFIG_SOC_SPI_PERIPH_NUM,
               "Select a general-purpose SPI host supported by this chip");
_Static_assert(CONFIG_LAB_RCP_UART >= 0 && CONFIG_LAB_RCP_UART < CONFIG_SOC_UART_HP_NUM,
               "Invalid RCP UART on this chip");

// Numeric Kconfig ranges include holes such as S3 GPIOs 22 through 25.
// Use the chip header's masks, including output capability for driven pins.
_Static_assert(GPIO_IS_VALID_GPIO(CONFIG_LAB_RCP_RX), "Invalid GPIO for RCP RX");
_Static_assert(GPIO_IS_VALID_OUTPUT_GPIO(CONFIG_LAB_RCP_TX), "Invalid GPIO for RCP TX");
_Static_assert(GPIO_IS_VALID_GPIO(CONFIG_ETHERNET_SPI_MISO_GPIO), "Invalid GPIO for MISO");
_Static_assert(GPIO_IS_VALID_OUTPUT_GPIO(CONFIG_ETHERNET_SPI_MOSI_GPIO), "Invalid GPIO for MOSI");
_Static_assert(GPIO_IS_VALID_OUTPUT_GPIO(CONFIG_ETHERNET_SPI_SCLK_GPIO), "Invalid GPIO for SCLK");
_Static_assert(GPIO_IS_VALID_OUTPUT_GPIO(CONFIG_ETHERNET_SPI_CS0_GPIO), "Invalid GPIO for CS");
#if CONFIG_ETHERNET_SPI_INT0_GPIO != -1
_Static_assert(GPIO_IS_VALID_GPIO(CONFIG_ETHERNET_SPI_INT0_GPIO), "Invalid GPIO for Ethernet IRQ");
#endif
#if CONFIG_ETHERNET_SPI_PHY_RST0_GPIO != -1
_Static_assert(GPIO_IS_VALID_OUTPUT_GPIO(CONFIG_ETHERNET_SPI_PHY_RST0_GPIO), "Invalid GPIO for PHY reset");
#endif

#endif

static esp_netif_t *ethernet;
static atomic_int mode;

static void ethernet_stopped(void *arg, esp_event_base_t base, int32_t event, void *data)
{
    if (data) restore_driver_stopped(*(esp_eth_handle_t *)data);
}

static void ethernet_down(void *arg, esp_event_base_t base, int32_t event, void *data)
{
    infra_disconnect();
}

static void ethernet_up(void *arg, esp_event_base_t base, int32_t event, void *data)
{
    if (tcpip_callback_wait(infra_router_interface, esp_netif_get_netif_impl(ethernet)) != ERR_OK)
        ESP_LOGW(TAG, "Ethernet IPv6 setup deferred to routing worker");
    else
        ESP_LOGI(TAG, "Ethernet up, IPv6 link-local setup checked");
}

static uint16_t service_port(const char *text)
{
    if (*text < '1' || *text > '9') return 0;
    char *end;
    unsigned long port = strtoul(text, &end, 10);
    return *end || port > 65535 ? 0 : (uint16_t)port;
}

static int lab_command(int argc, char **argv)
{
#ifdef LAB_BTMF
    if (argc == 2 && !strcmp(argv[1], "fragtimeouts")) {
        lab_frag_timeout_print();
        return 0;
    }
    if (argc == 2 && !strcmp(argv[1], "echoqueue")) {
        lab_echo_queue_print();
        return 0;
    }
#endif
#ifdef LAB_OTA
    if (argc == 2 && !strcmp(argv[1], "ota")) {
        trial_status();
        return 0;
    }
#endif
#ifdef LAB_SRP
#ifdef LAB_SRP_MDNS
#ifdef LAB_BTMF
    if (argc >= 3 && argc <= 6 && !strcmp(argv[1], "group")) {
        struct lab_group_request request = {0};
        if (argc >= 4) {
            bool standby = !strcmp(argv[2], "standby");
            int first = standby ? 3 : 2;
            request.automatic = argc == first + 3;
            if ((standby && !request.automatic) || (!standby && argc > 5) ||
                atomic_load(&mode) != (request.automatic ? AUTO : MANUAL) ||
                !(request.port = service_port(argv[first + 1])) ||
                inet_pton(AF_INET6, argv[first], request.address) != 1 ||
                (request.automatic && inet_pton(AF_INET6, argv[first + 2], request.host) != 1)) {
                puts("Use lab group ADDRESS PORT in manual mode or lab group [standby] ADDRESS PORT HOST in automatic mode.");
                return 1;
            }
            request.action = standby ? GROUP_STANDBY : GROUP_ON;
            if (standby) {
                if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return 1;
                request.expected_primary = lab_group_preflight(esp_openthread_get_instance(), request.address);
                esp_openthread_lock_release();
            }
        } else if (!strcmp(argv[2], "off")) request.action = GROUP_OFF;
        else if (strcmp(argv[2], "status")) return 1;
        if (tcpip_callback_wait(lab_group_control, &request) != ERR_OK) return 1;
        printf("group active=%d joined=%d port=%u queued=%u sent=%u dropped=%u ethernet=%u errors=%u rejected=%u pending=%d\n",
               request.active, request.joined, request.port, request.queued, request.sent,
               request.dropped, request.ethernet, request.errors, request.rejected, request.pending);
        return argc >= 4 && !request.active && !request.pending;
    }
    if (argc == 3 && !strcmp(argv[1], "btmf")) {
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return 1;
        otInstance *ot = esp_openthread_get_instance();
        bool ok = ot != NULL;
        if (!strcmp(argv[2], "on")) {
            int current = atomic_load(&mode);
            ok = ok && (current == MANUAL || current == AUTO) && infra_btmf_on(ot);
        }
        else if (!strcmp(argv[2], "off")) lab_btmf_stop(ot);
        else if (strcmp(argv[2], "status")) ok = false;
        lab_btmf_status();
        esp_openthread_lock_release();
        return ok ? 0 : 1;
    }
#endif
    if (argc == 3 && !strcmp(argv[1], "mld")) {
        struct lab_mld_snapshot s = {0};
        bool start = !strcmp(argv[2], "on");
        if (start) s.action = LAB_MLD_START;
        else if (!strcmp(argv[2], "off")) s.action = LAB_MLD_STOP;
        else if (strcmp(argv[2], "status")) return 1;
        if (tcpip_callback_wait(lab_mld_control, &s) != ERR_OK) return 1;
        printf("mld observing=%d forwarding=%d listeners=%u packets=%u joins=%u leaves=%u full=%u "
               "querier=%d queries=%u rejected=%u\n",
               s.active, s.forwarding, s.listeners, s.packets, s.joins, s.leaves, s.full,
               s.querier, s.queries, s.rejected);
#ifdef LAB_BBR
        printf("thread_mlr live=%d groups=%u applied=%u role_lost=%u aged_out=%u incomplete=%u\n",
               s.thread_live, s.thread_groups, s.applied, s.role_lost, s.aged_out, s.incomplete);
#endif
        return start && !s.active;
    }
    if (argc == 4 && !strcmp(argv[1], "srp") && !strcmp(argv[2], "mdns")) {
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return 1;
        otInstance *ot = esp_openthread_get_instance();
        bool ok = true;
        int current = atomic_load(&mode);
        if (!strcmp(argv[3], "on")) ok = (current == MANUAL || current == AUTO) && infra_mdns_on(ot, false);
        else if (!strcmp(argv[3], "require")) ok = current == AUTO && infra_mdns_on(ot, true);
        else if (!strcmp(argv[3], "follow")) ok = current == AUTO && infra_mdns_follow(ot);
        else if (!strcmp(argv[3], "off")) infra_mdns_off(ot);
        else ok = false;
        lab_srp_mdns_status(ot);
        lab_mdns_lwip_status();
        printf("mdns_required=%d\n", infra_mdns_required(ot));
        infra_mdns_follow_status();
        esp_openthread_lock_release();
        return ok ? 0 : 1;
    }
#endif
    if (argc == 3 && !strcmp(argv[1], "srp")) {
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return 1;
        otInstance *ot = esp_openthread_get_instance();
        bool ok = true;
        if (!strcmp(argv[2], "on")) {
            int current = atomic_load(&mode);
            ok = (current == MANUAL || current == AUTO) && infra_srp_on(ot);
        }
        else if (!strcmp(argv[2], "off")) {
#ifdef LAB_SRP_MDNS
            infra_mdns_off(ot);
#endif
            lab_srp_stop(ot);
        }
        else if (strcmp(argv[2], "status")) ok = false;
        lab_srp_status(ot);
#ifdef LAB_SRP_MDNS
        lab_mdns_lwip_status();
        printf("mdns_required=%d\n", infra_mdns_required(ot));
        infra_mdns_follow_status();
#endif
        esp_openthread_lock_release();
        if (!ok) puts("Use lab srp on/off/status. Start requires an active publication or ready routes in the mDNS profile, and an available server.");
        return ok ? 0 : 1;
    }
#endif
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    if (argc == 3 && !strcmp(argv[1], "usb") && !strcmp(argv[2], "timing")) {
        lab_usb_timing(usb_boot_id);
        return 0;
    }
    if (argc == 2 && !strcmp(argv[1], "usb")) {
        lab_usb_status();
#ifdef LAB_USB_RECOVERY
        printf("usb_boot_id=%016" PRIx64 "\n", usb_boot_id);
        printf("usb_quarantined=%u idle_attempts=%u spinel_confirmations=%u\n",
               (unsigned)atomic_load(&usb_quarantined), atomic_load(&usb_idle_attempts),
               atomic_load(&usb_confirmations));
#ifdef LAB_OTA
        printf("usb_restart_allowed=%d usb_trial_interrupted=%d\n",
               trial_usb_restart_allowed(), atomic_load(&usb_trial_interrupted));
#endif
#endif
        return 0;
    }
#endif
    if ((argc == 4 || argc == 3) && !strcmp(argv[1], "returntrace")) {
        struct lab_return_trace t = {.start = argc == 4};
        if (t.start) {
            if (atomic_load(&mode) != AUTO || inet_pton(AF_INET6, argv[2], t.host) != 1 ||
                inet_pton(AF_INET6, argv[3], t.peer) != 1) return 1;
        } else if (strcmp(argv[2], "end")) return 1;
        if (tcpip_callback_wait(lab_return_control, &t) != ERR_OK || !t.ok) return 1;
        if (t.start) puts("return_trace=armed");
        else printf("return_trace=end id=%u payload=%u seen=%016" PRIx64 " admitted=%016" PRIx64
                    " accepted=%016" PRIx64 " failed=%016" PRIx64 " elapsed_us=%u conflict=%u\n",
                    t.identifier, t.payload, t.seen, t.admitted, t.accepted, t.failed, t.elapsed_us,
                    (unsigned)t.conflict);
        return t.conflict ? 1 : 0;
    }
    if ((argc == 5 || argc == 3) && !strcmp(argv[1], "admittrace")) {
        struct lab_admit_trace t = {.start = argc == 5};
        if (t.start) {
            if (atomic_load(&mode) != AUTO || inet_pton(AF_INET6, argv[2], t.host) != 1 ||
                inet_pton(AF_INET6, argv[3], t.peer[0]) != 1 ||
                inet_pton(AF_INET6, argv[4], t.peer[1]) != 1) return 1;
        } else if (strcmp(argv[2], "end")) return 1;
        if (tcpip_callback_wait(lab_admit_control, &t) != ERR_OK || !t.ok) return 1;
        if (t.start) puts("admit_trace=armed");
        else printf("admit_trace=end x_id=%u x_payload=%u x=%016" PRIx64
                    " y_id=%u y_payload=%u y=%016" PRIx64 " elapsed_us=%u conflict=%u\n",
                    t.identifier[0], t.payload[0], t.admitted[0], t.identifier[1],
                    t.payload[1], t.admitted[1], t.elapsed_us, (unsigned)t.conflict);
        return t.conflict ? 1 : 0;
    }
    if ((argc == 4 || argc == 3) && !strcmp(argv[1], "reporttrace")) {
        struct lab_report_trace t = {.start = argc == 4};
        if (t.start) {
            if (atomic_load(&mode) != AUTO || inet_pton(AF_INET6, argv[2], t.host) != 1 ||
                inet_pton(AF_INET6, argv[3], t.peer) != 1) return 1;
        } else if (strcmp(argv[2], "end")) return 1;
        if (tcpip_callback_wait(lab_report_control, &t) != ERR_OK || !t.ok) return 1;
        if (t.start) puts("report_trace=armed");
        else printf("report_trace=end seen=%u admitted=%u first_us=%u elapsed_us=%u conflict=%u\n",
                    t.seen, t.admitted, t.first_us, t.elapsed_us, (unsigned)t.conflict);
        return t.conflict ? 1 : 0;
    }
    if ((argc == 4 || argc == 3) && !strcmp(argv[1], "droptrace")) {
        struct lab_drop_trace t = {.start = argc == 4};
        if (t.start) {
            if (atomic_load(&mode) != AUTO || inet_pton(AF_INET6, argv[2], t.host) != 1 ||
                inet_pton(AF_INET6, argv[3], t.peer) != 1) return 1;
        } else if (strcmp(argv[2], "end")) return 1;
        if (tcpip_callback_wait(lab_drop_control, &t) != ERR_OK || !t.ok) return 1;
        if (t.start) puts("drop_trace=armed");
        else printf("drop_trace=end id=%u payload=%u rejected=%016" PRIx64
                    " first_seq=%u first_us=%u conflict=%u\n", t.identifier, t.payload,
                    t.rejected, t.first_seq, t.first_us, (unsigned)t.conflict);
        return t.conflict ? 1 : 0;
    }
    if ((argc == 4 || argc == 3) && !strcmp(argv[1], "trace")) {
        struct lab_peer_trace t = {.start = argc == 4};
        if (t.start) {
            int current = atomic_load(&mode);
            // A former gateway stays in AUTO after lab stop. The TCP/IP
            // callback also requires forwarding off and a local Thread address.
            if ((current != IDLE && current != AUTO) || inet_pton(AF_INET6, argv[2], t.host) != 1 ||
                inet_pton(AF_INET6, argv[3], t.peer) != 1) return 1;
        } else if (strcmp(argv[2], "end")) return 1;
        if (tcpip_callback_wait(lab_peer_control, &t) != ERR_OK || !t.ok) return 1;
        if (t.start) puts("peer_trace=armed");
        else printf("peer_trace=end id=%u payload=%u rx=%016" PRIx64 " ok=%016" PRIx64
                    " err=%016" PRIx64 " conflict=%u\n", t.identifier, t.payload, t.received,
                    t.accepted, t.failed, (unsigned)t.conflict);
        return t.conflict ? 1 : 0;
    }
    if (argc == 2 && !strcmp(argv[1], "rio")) {
        if (atomic_load(&mode) == AUTO && infra_rio_status()) return 0;
        puts("rio unavailable");
        return 1;
    }
    if (argc == 2 && !strcmp(argv[1], "health")) return lab_health();
    if (argc >= 2 && !strcmp(argv[1], "boot"))
        return boot_command(argc, argv, atomic_load(&mode) == AUTO);
    if (argc == 2 && !strcmp(argv[1], "stop")) {
        if (cancel_restore(&mode)) {
            int result = atomic_load(&mode);
            if (result == STOP_FAILED) return 1;
            puts(result == IDLE ? "Boot restore cancelled for this session. Use lab boot off to disable future starts." :
                 "Boot restore cancellation requested. Waiting for Ethernet cleanup.");
            return 0;
        }
    }
    if (argc == 3 && !strcmp(argv[1], "reverse") && !strcmp(argv[2], "off")) {
        lab_reverse_off();
        puts("manual_reverse_echo=0\nauto_reverse_echo=0");
        return 0;
    }
    if (argc == 3 && !strcmp(argv[1], "service") && !strcmp(argv[2], "off")) {
        lab_service_off();
        puts("manual_service=off\nauto_matter=0");
        return 0;
    }
    if (atomic_load(&mode) >= WAITING &&
        !(argc == 2 && (!strcmp(argv[1], "status") || !strcmp(argv[1], "stats")))) {
        puts(atomic_load(&mode) == STOP_FAILED ? "Ethernet stop failed. Reboot before retrying routing." :
             "Boot restore pending. Retry lab stop between connection attempts.");
        return 1;
    }
    if (argc == 4 && !strcmp(argv[1], "reverse") && atomic_load(&mode) == AUTO) {
        struct lab_pair pair = { .session = lab_generation(), .discovery = lab_discovery_epoch() };
        lab_reverse_off();
        if (!lab_auto_ready() || inet_pton(AF_INET6, argv[2], pair.host) != 1 ||
            inet_pton(AF_INET6, argv[3], pair.peer) != 1 ||
            tcpip_callback_wait(lab_pair_control, &pair) != ERR_OK || !pair.accepted) {
            puts("Use lab reverse HOST PEER with ready automatic routes and non-router IPv6 addresses.");
            return 1;
        }
        puts("auto_reverse_echo=1");
        return 0;
    }
    if (argc == 3 && !strcmp(argv[1], "reverse") && atomic_load(&mode) == MANUAL &&
        !strcmp(argv[2], "on")) {
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) {
            puts("OpenThread busy. Retry lab reverse on.");
            return 1;
        }
        bool ok = infra_reverse_on(esp_openthread_get_instance());
        esp_openthread_lock_release();
        if (!ok) puts("Reverse echo requires lab publish and a ready Ethernet gateway.");
        printf("manual_reverse_echo=%d\n", lab_reverse_enabled());
        return ok ? 0 : 1;
    }
    if (argc >= 2 && !strcmp(argv[1], "service")) {
        if (argc >= 3 && !strcmp(argv[2], "matter") && atomic_load(&mode) == AUTO) {
            struct lab_matter pin = { .session = lab_generation(), .discovery = lab_discovery_epoch(),
                                      .dual = argc == 7 };
            lab_service_off();
            if (!lab_auto_ready() || (argc != 6 && !pin.dual) ||
                !(pin.client_port = service_port(argv[4])) ||
                inet_pton(AF_INET6, argv[3], pin.host) != 1 ||
                inet_pton(AF_INET6, argv[5], pin.peer) != 1 ||
                (pin.dual && inet_pton(AF_INET6, argv[6], pin.second) != 1) ||
                tcpip_callback_wait(lab_matter_control, &pin) != ERR_OK || !pin.accepted) {
                puts("Use lab service matter HOST CLIENT_PORT PEER [SECOND] with ready automatic routes, distinct non-router IPv6 addresses and a client port of 1-65535.");
                return 1;
            }
            puts("auto_matter=1");
            return 0;
        }
        bool reports = argc == 3 && !strcmp(argv[2], "reports");
        uint8_t proto = 0;
        uint16_t port = 0;
        if (argc == 4) {
            proto = !strcmp(argv[2], "udp") ? SERVICE_UDP : !strcmp(argv[2], "tcp") ? SERVICE_TCP : 0;
            port = service_port(argv[3]);
        }
        if (atomic_load(&mode) != MANUAL || (!reports && (!proto || !port))) {
            puts("Use lab service udp|tcp PORT (1-65535) or lab service reports (UDP 5540) after lab publish, or lab service off.");
            puts("In automatic mode use lab service matter HOST CLIENT_PORT PEER [SECOND].");
            return 1;
        }
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) {
            puts("OpenThread busy. Retry lab service.");
            return 1;
        }
        otInstance *ot = esp_openthread_get_instance();
        bool ok = reports ? infra_service_reports_on(ot) : infra_service_on(ot, proto, port);
        esp_openthread_lock_release();
        if (!ok) puts("Service forwarding requires lab publish and a ready Ethernet gateway.");
        lab_stats();
        return ok ? 0 : 1;
    }
    bool stop_ok = true;
    if (argc == 2 && strcmp(argv[1], "auto") == 0 && atomic_load(&mode) != MANUAL) {
        otError err = start_auto_routing(&mode);
        if (err != OT_ERROR_NONE) {
            printf("Automatic routing failed (%s). Check Ethernet, lab dataset and router or leader role.\n", otThreadErrorToString(err));
            return 1;
        }
    } else if (argc == 2 && strcmp(argv[1], "stop") == 0 && atomic_load(&mode) == AUTO) {
        stop_ok = infra_stop();
    } else if (argc == 2 && strcmp(argv[1], "publish") == 0 && atomic_load(&mode) != AUTO) {
        otError result = start_manual_routing(&mode);
        if (result != OT_ERROR_NONE) {
            printf("Publish failed (%s). Check Ethernet and isolated " LAB_NAME " leader.\n",
                   otThreadErrorToString(result));
            return 1;
        }
    } else if (argc == 2 && strcmp(argv[1], "status") == 0) {
        restore_status();
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return 1;
        otInstance *ot = esp_openthread_get_instance();
        if (!ot) {
            esp_openthread_lock_release();
            puts("OpenThread instance unavailable.");
            return 1;
        }
        otDeviceRole role = otThreadGetDeviceRole(ot);
        unsigned channel = otLinkGetChannel(ot);
        // Bind the short address to this role and partition before a fault.
        // A rejoining router may be assigned a different RLOC16.
        unsigned rloc = otThreadGetRloc16(ot);
        unsigned partition = otThreadGetPartitionId(ot);
        const char *version = otPlatRadioGetVersionString(ot);
        char radio[128];
        snprintf(radio, sizeof(radio), "%s", version ? version : "unknown");
        esp_openthread_lock_release();
        // The IDF startup log normally abbreviates the ELF digest. Record
        // all 32 bytes so bench runs can be paired with verified artifacts.
        const esp_app_desc_t *app = esp_app_get_description();
        char digest[2 * sizeof(app->app_elf_sha256) + 1];
        for (size_t i = 0; i < sizeof(app->app_elf_sha256); i++)
            snprintf(digest + 2 * i, 3, "%02x", (unsigned)app->app_elf_sha256[i]);
        printf("app_elf_sha256=%s\n", digest);
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
        printf("host=%s usb_cdc=%04x:%04x baud=%d role=%s channel=%u rcp=%s\n",
               CONFIG_IDF_TARGET, CONFIG_P4_ZBT2_USB_VID, CONFIG_P4_ZBT2_USB_PID,
               CONFIG_P4_ZBT2_BAUDRATE, otThreadDeviceRoleToString(role), channel, radio);
#else
        printf("host=%s uart=%d rx=%d tx=%d baud=%d role=%s channel=%u rcp=%s\n",
               CONFIG_IDF_TARGET, CONFIG_LAB_RCP_UART, CONFIG_LAB_RCP_RX,
               CONFIG_LAB_RCP_TX, CONFIG_LAB_RCP_BAUD, otThreadDeviceRoleToString(role), channel, radio);
#endif
        if (role == OT_DEVICE_ROLE_ROUTER || role == OT_DEVICE_ROLE_LEADER)
            printf("thread_router rloc16=%04x partition=%u\n", rloc, partition);
#if CONFIG_OPENTHREAD_RADIO_SPINEL_UART
        printf("uart_boot_id=%016" PRIx64 "\n", uart_boot_id);
#elif CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
        printf("p4_boot_id=%016" PRIx64 "\n", usb_boot_id);
#endif
    } else if (argc != 2 || strcmp(argv[1], "stats") != 0) {
        puts("Usage: lab publish | reverse on/off | reverse HOST PEER | service udp|tcp PORT/reports/off | service matter HOST CLIENT_PORT PEER [SECOND] | trace HOST PEER | trace end | admittrace HOST X Y | admittrace end | returntrace HOST PEER | returntrace end | droptrace HOST PEER | droptrace end | reporttrace HOST PEER | reporttrace end | auto | stop | stats | status | rio | health | boot" SRP_HELP BTMF_HELP OTA_HELP USB_HELP ". Reboot to switch modes.");
        return 1;
    }
    if (atomic_load(&mode) == AUTO) infra_status();
    lab_stats();
    if (!stop_ok) puts("Withdrawal incomplete. Verify gateway and peer routes before disconnecting.");
    return stop_ok ? 0 : 1;
}

void app_main(void)
{
#ifdef LAB_OTA
    trial_begin();
#endif
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_vfs_eventfd_config_t fds = { .max_fds = 4 };
    ESP_ERROR_CHECK(esp_vfs_eventfd_register(&fds));

    esp_console_repl_t *repl = NULL;
    esp_console_repl_config_t repl_cfg = ESP_CONSOLE_REPL_CONFIG_DEFAULT();
    repl_cfg.prompt = "open-br>";
    repl_cfg.max_cmdline_length = 512;
    repl_cfg.task_stack_size = 6144;
    esp_console_dev_usb_serial_jtag_config_t usb = ESP_CONSOLE_DEV_USB_SERIAL_JTAG_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_console_new_repl_usb_serial_jtag(&usb, &repl_cfg, &repl));

    if (!lab_storage_ready(repl)) {
#ifdef LAB_OTA
        trial_finish(false);
#endif
        return;
    }

    esp_eth_handle_t *drivers = NULL;
    uint8_t count = 0;
    ESP_ERROR_CHECK(ethernet_init_all(&drivers, &count));
    ESP_ERROR_CHECK(count == 1 ? ESP_OK : ESP_ERR_INVALID_STATE);
    esp_netif_config_t config = ESP_NETIF_DEFAULT_ETH();
    ethernet = esp_netif_new(&config);
    ESP_ERROR_CHECK(ethernet ? ESP_OK : ESP_ERR_NO_MEM);
    ESP_ERROR_CHECK(esp_netif_attach(ethernet, esp_eth_new_netif_glue(drivers[0])));
    ESP_ERROR_CHECK(esp_event_handler_register(ETH_EVENT, ETHERNET_EVENT_CONNECTED, ethernet_up, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(ETH_EVENT, ETHERNET_EVENT_DISCONNECTED, ethernet_down, NULL));

    // Use a preprogrammed Spinel radio. No updater, boot or reset GPIOs.
    static const esp_openthread_config_t ot = {
        .netif_config = ESP_NETIF_DEFAULT_OPENTHREAD(),
        .platform_config = {
            .radio_config = {
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
                .radio_mode = RADIO_MODE_TRANSPORT,
                .radio_transport_config = {
#ifdef LAB_USB_RECOVERY
                    .transport_tx = lab_usb_tx,
                    .transport_rx = lab_usb_receive,
#else
                    .transport_tx = usb_rcp_transport_tx,
                    .transport_rx = usb_rcp_transport_rx,
#endif
                    .bus_speed = CONFIG_P4_ZBT2_BAUDRATE,
                },
#else
                .radio_mode = RADIO_MODE_UART_RCP,
                .radio_uart_config = {
                    .port = CONFIG_LAB_RCP_UART,
                    .rx_pin = CONFIG_LAB_RCP_RX, .tx_pin = CONFIG_LAB_RCP_TX,
                    .uart_config = {
                        .baud_rate = CONFIG_LAB_RCP_BAUD, .data_bits = UART_DATA_8_BITS,
                        .parity = UART_PARITY_DISABLE, .stop_bits = UART_STOP_BITS_1,
                        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE, .source_clk = UART_SCLK_DEFAULT,
                    },
                },
#endif
            },
            .host_config.host_connection_mode = HOST_CONNECTION_MODE_NONE,
            .port_config = { .storage_partition_name = "br_lab", .netif_queue_size = 10,
                             .task_queue_size = 10 },
        },
    };
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    ESP_ERROR_CHECK(usb_rcp_start());
    // Diagnostic correlation only. A CDC reconnect keeps the current boot ID.
    esp_fill_random(&usb_boot_id, sizeof(usb_boot_id));
#ifdef LAB_USB_RECOVERY
    ESP_ERROR_CHECK(xTaskCreate(usb_watch, "usb_watch", 4096, NULL, 3, NULL) == pdPASS
                        ? ESP_OK : ESP_ERR_NO_MEM);
#endif
    ESP_ERROR_CHECK(usb_rcp_wait_ready());
#ifdef LAB_USB_RECOVERY
    atomic_store(&usb_stage, LAB_USB_WAIT_OT);
    otExitSetHandler(lab_usb_startup_exit, &usb_startup_query);
    esp_openthread_register_rcp_failure_handler(lab_usb_on_failure);
    esp_openthread_set_compatibility_error_callback(lab_usb_incompatible);
    esp_openthread_set_coprocessor_reset_failure_callback(lab_usb_reset_failed);
#endif
#endif
#if CONFIG_OPENTHREAD_RADIO_SPINEL_UART
    // Correlate status polls across an RCP reset without writing flash.
    esp_fill_random(&uart_boot_id, sizeof(uart_boot_id));
    otExitSetHandler(lab_uart_startup_exit, NULL);
    esp_openthread_set_compatibility_error_callback(lab_uart_incompatible);
    esp_openthread_set_coprocessor_reset_failure_callback(lab_uart_reset_failed);
#endif
    ESP_ERROR_CHECK(esp_openthread_start(&ot));
    struct netif *lan = esp_netif_get_netif_impl(ethernet);
    struct netif *mesh = esp_netif_get_netif_impl(esp_netif_get_handle_from_ifkey("OT_DEF"));
    ESP_ERROR_CHECK(lan && mesh && lan != mesh ? ESP_OK : ESP_ERR_INVALID_STATE);
    lab_bind(lan, mesh);
    infra_bind(ethernet);
    ESP_ERROR_CHECK(esp_openthread_lock_acquire(portMAX_DELAY) ? ESP_OK : ESP_FAIL);
    otInstance *instance = esp_openthread_get_instance();
#ifdef LAB_OTA
    // Spinel caches the RCP version during initialization, even on idle boots.
    const char *version = instance ? otPlatRadioGetVersionString(instance) : NULL;
    bool radio_ready = version && version[0];
#endif
    ESP_ERROR_CHECK(instance ? ESP_OK : ESP_ERR_INVALID_STATE);
#ifdef LAB_USB_RECOVERY
    ESP_ERROR_CHECK(esp_openthread_platform_workflow_register(usb_update, usb_process, "openbr_usb"));
    atomic_store(&usb_stage, LAB_USB_RUNNING);
#endif
#if CONFIG_OPENTHREAD_RADIO_SPINEL_UART || defined(LAB_USB_RECOVERY)
    // Registration is process-wide. Clear it under the OT lock before normal operation.
    otExitSetHandler(NULL, NULL);
#endif
    otError err = otSetStateChangedCallback(instance, infra_thread_changed, instance);
    lab_health_watch_echo(instance);
    esp_openthread_lock_release();
    ESP_ERROR_CHECK(err == OT_ERROR_NONE ? ESP_OK : ESP_FAIL);
    restore_bind(drivers[0], ethernet);
    // Register after esp_eth_new_netif_glue so STOP has finished netif
    // cleanup before a cancelled restore can expose IDLE to the console.
    ESP_ERROR_CHECK(esp_event_handler_register(ETH_EVENT, ETHERNET_EVENT_STOP, ethernet_stopped, NULL));

    const esp_console_cmd_t cmd = { .command = "lab", .help = "publish | reverse on/off | reverse HOST PEER | service udp|tcp PORT/reports/off | service matter HOST CLIENT_PORT PEER [SECOND] | trace HOST PEER | trace end | admittrace HOST X Y | admittrace end | returntrace HOST PEER | returntrace end | droptrace HOST PEER | droptrace end | reporttrace HOST PEER | reporttrace end | auto | stop | stats | status | rio | health | boot" SRP_HELP BTMF_HELP OTA_HELP USB_HELP, .func = lab_command };
    ESP_ERROR_CHECK(esp_console_cmd_register(&cmd));
    enum boot_result boot = boot_join();
    bool restore_created = false;
    if (boot == BOOT_JOINED) {
        atomic_store(&mode, WAITING);
        restore_created = xTaskCreate(restore_routing, "br_restore", 6144, &mode, 3, NULL) == pdPASS;
        if (!restore_created) {
            atomic_store(&mode, IDLE);
            puts("Thread started but restore task unavailable. Use lab auto.");
        } else {
            puts("Boot restore waiting for Thread router or leader and Ethernet.");
        }
    } else {
        ESP_LOGI(TAG, "Thread idle. Configure a private " LAB_NAME " mesh before lab publish or lab auto.");
    }
    ESP_ERROR_CHECK(esp_console_start_repl(repl));
#ifdef LAB_OTA
    trial_checkpoint(boot_checkpoint(boot, radio_ready, restore_created));
#endif
}
