#include <stdio.h>
#include <string.h>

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
#include "nvs_flash.h"
#include "openthread/border_router.h"
#include "openthread/thread.h"

#include "forward.h"
#include "policy.h"

#define TAG "open_br"
#define LAB_NAME "OpenBR-Lab"

static void ethernet_up(void *arg, esp_event_base_t base, int32_t event, void *data)
{
    esp_netif_t *eth = arg;
    esp_ip6_addr_t addr = {0};
    memcpy(addr.addr, ethernet_router, 16);
    ESP_ERROR_CHECK(esp_netif_create_ip6_linklocal(eth));
    ESP_ERROR_CHECK(esp_netif_add_ip6_address(eth, addr, true));
    ESP_LOGI(TAG, "Ethernet up at fd5a:33b4:1701:1::1/64");
}

static otError publish(otInstance *ot)
{
    if (otThreadGetDeviceRole(ot) != OT_DEVICE_ROLE_LEADER ||
        strcmp(otThreadGetNetworkName(ot), LAB_NAME) != 0)
        return OT_ERROR_INVALID_STATE;

    // A stable SLAAC prefix for the peer and a specific return route.
    // No default route or Ethernet router advertisements.
    otBorderRouterConfig mesh = {
        .mPrefix.mLength = 64, .mStable = true, .mOnMesh = true,
        .mSlaac = true, .mPreferred = true,
    };
    otExternalRouteConfig lan = { .mPrefix.mLength = 64, .mStable = true };
    memcpy(mesh.mPrefix.mPrefix.mFields.m8, thread_prefix, 8);
    memcpy(lan.mPrefix.mPrefix.mFields.m8, ethernet_router, 8);
    otError result = otBorderRouterAddOnMeshPrefix(ot, &mesh);
    if (result == OT_ERROR_NONE) result = otBorderRouterAddRoute(ot, &lan);
    if (result == OT_ERROR_NONE) result = otBorderRouterRegister(ot);
    return result;
}

static int lab_command(int argc, char **argv)
{
    if (argc == 2 && strcmp(argv[1], "publish") == 0) {
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return 1;
        otError result = publish(esp_openthread_get_instance());
        esp_openthread_lock_release();
        if (result != OT_ERROR_NONE) {
            printf("Publish failed (%s). Use an isolated " LAB_NAME " leader.\n",
                   otThreadErrorToString(result));
            return 1;
        }
        lab_enable();
    } else if (argc != 2 || strcmp(argv[1], "stats") != 0) {
        puts("Usage: lab publish | lab stats");
        return 1;
    }
    lab_stats();
    return 0;
}

void app_main(void)
{
    ESP_ERROR_CHECK(nvs_flash_init());
    ESP_ERROR_CHECK(nvs_flash_init_partition("br_lab"));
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

    esp_eth_handle_t *drivers = NULL;
    uint8_t count = 0;
    ESP_ERROR_CHECK(ethernet_init_all(&drivers, &count));
    ESP_ERROR_CHECK(count == 1 ? ESP_OK : ESP_ERR_INVALID_STATE);
    esp_netif_config_t config = ESP_NETIF_DEFAULT_ETH();
    esp_netif_t *eth = esp_netif_new(&config);
    ESP_ERROR_CHECK(eth ? ESP_OK : ESP_ERR_NO_MEM);
    ESP_ERROR_CHECK(esp_netif_attach(eth, esp_eth_new_netif_glue(drivers[0])));
    ESP_ERROR_CHECK(esp_event_handler_register(ETH_EVENT, ETHERNET_EVENT_CONNECTED, ethernet_up, eth));

    // The H2 is an existing Spinel radio. No updater, boot or reset GPIOs.
    static const esp_openthread_config_t ot = {
        .netif_config = ESP_NETIF_DEFAULT_OPENTHREAD(),
        .platform_config = {
            .radio_config = {
                .radio_mode = RADIO_MODE_UART_RCP,
                .radio_uart_config = {
                    .port = 1, .rx_pin = 17, .tx_pin = 18,
                    .uart_config = {
                        .baud_rate = 460800, .data_bits = UART_DATA_8_BITS,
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
    struct netif *lan = esp_netif_get_netif_impl(eth);
    struct netif *mesh = esp_netif_get_netif_impl(esp_netif_get_handle_from_ifkey("OT_DEF"));
    ESP_ERROR_CHECK(lan && mesh && lan != mesh ? ESP_OK : ESP_ERR_INVALID_STATE);
    lab_bind(lan, mesh);
    ESP_ERROR_CHECK(esp_eth_start(drivers[0]));

    const esp_console_cmd_t cmd = { .command = "lab", .help = "publish | stats", .func = lab_command };
    ESP_ERROR_CHECK(esp_console_cmd_register(&cmd));
    ESP_LOGI(TAG, "Thread idle. Configure a private " LAB_NAME " mesh before lab publish.");
    ESP_ERROR_CHECK(esp_console_start_repl(repl));
}
