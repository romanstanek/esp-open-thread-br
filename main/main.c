#include <stdio.h>
#include <stdatomic.h>
#include "boot.h"
#include "health.h"
#include "lwip/tcpip.h"
#include <string.h>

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

#define TAG "open_br"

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

static esp_netif_t *ethernet;
static esp_eth_handle_t driver;
static bool started;

// An idle reboot must not answer neighbor probes for a cached next hop.
// Only the console or a verified opt-in boot profile starts Ethernet.
static bool ensure_driver(void)
{
    if (!started) {
        if (esp_eth_start(driver) != ESP_OK) return false;
        started = true;
    }
    return true;
}

static bool start_ethernet(void)
{
    if (!ensure_driver()) return false;
    for (unsigned i = 0; i < 60 && !esp_netif_is_netif_up(ethernet); i++)
        vTaskDelay(pdMS_TO_TICKS(100));
    return esp_netif_is_netif_up(ethernet);
}

static void router_interface(void *arg)
{
#if CONFIG_ETHERNET_SPI_DEV0_W5500 && LWIP_IPV6_MLD
    // The W5500 always accepts 33:33 frames and cannot remove an IPv6
    // MAC filter. Keep lwIP MLD membership and IPv4 filtering intact.
    netif_set_mld_mac_filter((struct netif *)arg, NULL);
#endif
#if LWIP_IPV6_AUTOCONFIG
    // netif_add resets this flag when the Ethernet driver starts.
    struct netif *net = arg;
    netif_set_ip6_autoconfig_enabled(net, 0);
#endif
}

static void ethernet_down(void *arg, esp_event_base_t base, int32_t event, void *data)
{
    infra_disconnect();
}

static void ethernet_up(void *arg, esp_event_base_t base, int32_t event, void *data)
{
    if (tcpip_callback_wait(router_interface, esp_netif_get_netif_impl(ethernet)) != ERR_OK ||
        esp_netif_create_ip6_linklocal(ethernet) != ESP_OK) {
        ESP_LOGW(TAG, "Ethernet IPv6 setup failed, retry on reconnect");
        return;
    }
    ESP_LOGI(TAG, "Ethernet up, IPv6 link-local configured");
}

// Exactly one owner may issue routing commands during boot. The console
// remains usable while Thread attaches or the Ethernet cable is absent.
enum mode { IDLE, MANUAL, AUTO, WAITING, STARTING, STOP_FAILED };
static atomic_int mode;

// Hold STARTING until cleanup finishes so a console retry cannot race stop.
static void abandon_restore(void)
{
    if (started && esp_eth_stop(driver) != ESP_OK) {
        puts("Ethernet stop failed. Reboot before retrying routing.");
        atomic_store(&mode, STOP_FAILED);
        return;
    }
    started = false;
    atomic_store(&mode, IDLE);
}

static bool cancel_restore(void)
{
    int expected = WAITING;
    if (!atomic_compare_exchange_strong(&mode, &expected, STARTING)) return false;
    abandon_restore();
    return true;
}

static void restore_routing(void *arg)
{
    for (;;) {
        if (atomic_load(&mode) != WAITING) break;
        esp_openthread_lock_acquire(portMAX_DELAY);
        otInstance *ot = esp_openthread_get_instance();
        otDeviceRole role = otThreadGetDeviceRole(ot);
        bool valid = role != OT_DEVICE_ROLE_DISABLED && boot_matches(ot);
        esp_openthread_lock_release();
        int expected = WAITING;
        if (!valid) {
            puts("Boot restore cancelled. Verify the active dataset and Thread state.");
            cancel_restore();
            break;
        }
        if (lab_role_allowed(role, true)) {
            if (!atomic_compare_exchange_strong(&mode, &expected, STARTING)) break;
            if (ensure_driver() && esp_netif_is_netif_up(ethernet)) {
                otError err = infra_start_with(start_ethernet, boot_apply);
                if (err == OT_ERROR_NONE) atomic_store(&mode, AUTO);
                else abandon_restore();
                if (err != OT_ERROR_NONE) puts("Boot restore failed. Check lab status and dataset.");
                break;
            }
            atomic_store(&mode, WAITING);
        }
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
    vTaskDelete(NULL);
}

static int lab_command(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "health")) return lab_health();
    if (argc >= 2 && !strcmp(argv[1], "boot"))
        return boot_command(argc, argv, atomic_load(&mode) == AUTO);
    if (argc == 2 && !strcmp(argv[1], "stop")) {
        if (cancel_restore()) {
            if (atomic_load(&mode) == STOP_FAILED) return 1;
            puts("Boot restore cancelled for this session. Use lab boot off to disable future starts.");
            return 0;
        }
    }
    if (atomic_load(&mode) >= WAITING &&
        !(argc == 2 && (!strcmp(argv[1], "status") || !strcmp(argv[1], "stats")))) {
        puts(atomic_load(&mode) == STOP_FAILED ? "Ethernet stop failed. Reboot before retrying routing." :
             "Boot restore pending. Retry lab stop between connection attempts.");
        return 1;
    }
    if (argc == 2 && strcmp(argv[1], "auto") == 0 && mode != MANUAL) {
        otError err = infra_start(start_ethernet);
        if (err != OT_ERROR_NONE) {
            printf("Automatic routing failed (%s). Check Ethernet, lab dataset and router or leader role.\n", otThreadErrorToString(err));
            return 1;
        }
        mode = AUTO;
    } else if (argc == 2 && strcmp(argv[1], "stop") == 0 && mode == AUTO) {
        infra_stop();
    } else if (argc == 2 && strcmp(argv[1], "publish") == 0 && mode != AUTO) {
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return 1;
        otError result = infra_publish(esp_openthread_get_instance());
        esp_openthread_lock_release();
        if (result != OT_ERROR_NONE) {
            printf("Publish failed (%s). Use an isolated " LAB_NAME " leader.\n",
                   otThreadErrorToString(result));
            return 1;
        }
        mode = MANUAL;
        // Manual publication can also be used before the cable is plugged in.
        if (!start_ethernet()) puts("Waiting for Ethernet. Retry lab publish if needed.");
    } else if (argc == 2 && strcmp(argv[1], "status") == 0) {
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return 1;
        otInstance *ot = esp_openthread_get_instance();
        otDeviceRole role = otThreadGetDeviceRole(ot);
        unsigned channel = otLinkGetChannel(ot);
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
        printf("host=%s uart=%d rx=%d tx=%d baud=%d role=%s channel=%u rcp=%s\n",
               CONFIG_IDF_TARGET, CONFIG_LAB_RCP_UART, CONFIG_LAB_RCP_RX,
               CONFIG_LAB_RCP_TX, CONFIG_LAB_RCP_BAUD, otThreadDeviceRoleToString(role), channel, radio);
    } else if (argc != 2 || strcmp(argv[1], "stats") != 0) {
        puts("Usage: lab publish | auto | stop | stats | status | health | boot. Reboot to switch modes.");
        return 1;
    }
    if (mode == AUTO) infra_status();
    lab_stats();
    return 0;
}

void app_main(void)
{
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_vfs_eventfd_config_t fds = { .max_fds = 4 };
    ESP_ERROR_CHECK(esp_vfs_eventfd_register(&fds));

    esp_console_repl_t *repl = NULL;
    esp_console_repl_config_t repl_cfg = ESP_CONSOLE_REPL_CONFIG_DEFAULT();
    repl_cfg.prompt = "open-br>";
    repl_cfg.max_cmdline_length = 512;
    esp_console_dev_usb_serial_jtag_config_t usb = ESP_CONSOLE_DEV_USB_SERIAL_JTAG_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_console_new_repl_usb_serial_jtag(&usb, &repl_cfg, &repl));

    if (!lab_storage_ready(repl)) return;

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
            },
            .host_config.host_connection_mode = HOST_CONNECTION_MODE_NONE,
            .port_config = { .storage_partition_name = "br_lab", .netif_queue_size = 10,
                             .task_queue_size = 10 },
        },
    };
    ESP_ERROR_CHECK(esp_openthread_start(&ot));
    struct netif *lan = esp_netif_get_netif_impl(ethernet);
    struct netif *mesh = esp_netif_get_netif_impl(esp_netif_get_handle_from_ifkey("OT_DEF"));
    ESP_ERROR_CHECK(lan && mesh && lan != mesh ? ESP_OK : ESP_ERR_INVALID_STATE);
    lab_bind(lan, mesh);
    infra_bind(ethernet);
    ESP_ERROR_CHECK(esp_openthread_lock_acquire(portMAX_DELAY) ? ESP_OK : ESP_FAIL);
    otInstance *instance = esp_openthread_get_instance();
    otError err = otSetStateChangedCallback(instance, infra_thread_changed, instance);
    esp_openthread_lock_release();
    ESP_ERROR_CHECK(err == OT_ERROR_NONE ? ESP_OK : ESP_FAIL);
    driver = drivers[0];

    const esp_console_cmd_t cmd = { .command = "lab", .help = "publish | auto | stop | stats | status | health | boot", .func = lab_command };
    ESP_ERROR_CHECK(esp_console_cmd_register(&cmd));
    if (boot_join()) {
        atomic_store(&mode, WAITING);
        if (xTaskCreate(restore_routing, "br_restore", 6144, NULL, 3, NULL) != pdPASS) {
            atomic_store(&mode, IDLE);
            puts("Thread started but restore task unavailable. Use lab auto.");
        } else {
            puts("Boot restore waiting for Thread router or leader and Ethernet.");
        }
    } else {
        ESP_LOGI(TAG, "Thread idle. Configure a private " LAB_NAME " mesh before lab publish or lab auto.");
    }
    ESP_ERROR_CHECK(esp_console_start_repl(repl));
}
