// Keep the pinned CDC driver and its fake host in C, including its halt trap.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wreturn-type"
#define main transport_test_main
#define esp_openthread_transport_notify_host_rx fake_transport_notify_host_rx
#include "stubs.h"
static esp_err_t dispatch_cdc_tx(cdc_acm_dev_hdl_t, const void *, size_t, unsigned);
#include "transport.c"
#undef esp_openthread_transport_notify_host_rx
#undef main
#pragma GCC diagnostic pop
#include "usb_recovery.h"
#include "usb_status.h"

// Intercept only the first CDC write after reopening. Later writes carry
// startup queries handled by the ordinary Spinel transport callback.
static void (*on_reset)(const void *, size_t, esp_err_t);
void dispatch_expect_reset(void (*check)(const void *, size_t, esp_err_t))
{
    assert(!on_reset);
    on_reset = check;
}

static unsigned next_tx_ms;

static esp_err_t dispatch_cdc_tx(cdc_acm_dev_hdl_t dev, const void *data, size_t len, unsigned timeout)
{
    esp_err_t result = cdc_acm_host_data_tx_blocking(dev, data, len, timeout);
    if (next_tx_ms) {
        assert(timeout == 1000 && next_tx_ms <= timeout);
        // The pinned mock advances another 100 us on the driver's ending timer read.
        clock_us += next_tx_ms * 1000 - 100;
        next_tx_ms = 0;
    }
    if (on_reset) {
        assert(driver_open && !used && opens == 2 && closes == 1 && resets == 1);
        on_reset(data, len, result);
        on_reset = NULL;
    }
    return result;
}

void dispatch_tx_failure(void (*reset)(void))
{
    next_tx_ms = 1000;
    tx_error = ESP_ERR_TIMEOUT;
    if (!setjmp(parked)) {
        reset();
        assert(false);
    }
    usb_rcp_stats_t stats;
    usb_rcp_get_stats(&stats);
    assert(!on_reset && !restarts && stats.halted && stats.fault && !stats.ready);
    assert(stats.recoveries == 1 && stats.tx_failures == 1 && !stats.tx_bytes);
    assert(!next_tx_ms && stats.tx_max_us == 1000000);
    lab_usb_timing(0xab);
    assert(!strcmp(stats.halt_reason.reason, "Spinel reset TX failed"));
    puts("PASS  failed Spinel stack reset write parks the recovered CDC transport");
}

void dispatch_test(void (*reset)(void), void (*bind_handler)(void), void (*send_frame)(void))
{
    usb_rcp_stats_t stats;
    assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
    next_tx_ms = 999;
    send_frame();
    usb_rcp_get_stats(&stats);
    assert(!next_tx_ms && stats.tx_max_us == 999000 && stats.tx_bytes);
    assert(stats.ready && !stats.fault && !stats.halted && !stats.disconnects);
    assert(!stats.tx_failures && !stats.usb_errors && !stats.rx_overflows);
    assert(!stats.recovery_attempts && !stats.recoveries && !stats.rcp_restorations);
    lab_usb_timing(0xcd);
    uint32_t initial_bytes = stats.tx_bytes;
    puts("PASS  999 ms CDC write raises TX high-water mark without USB errors or recovery");
    assert(callbacks.data_cb((const uint8_t *)"old", 3, NULL));
    disconnect();
    reset();
    usb_rcp_get_stats(&stats);
    assert(!stats.ready && stats.fault && !stats.recovery_attempts && !stats.recoveries);
    assert(opens == 1 && !closes && !resets && used == 3);
    puts("PASS  unregistered ESP Spinel reset returns success without CDC recovery");

    bind_handler();
    failures = 2;
    reset();
    usb_rcp_get_stats(&stats);
    assert(stats.ready && !stats.fault && !stats.halted && stats.recoveries == 1);
    assert(stats.recovery_attempts == 3 && opens == 4 && closes == 1 && resets == 1);
    assert(driver_open && !used && !stats.rcp_restorations);
    uint32_t reset_bytes = stats.tx_bytes;
    assert(reset_bytes == initial_bytes + 7);
    send_frame();
    usb_rcp_get_stats(&stats);
    assert(stats.tx_bytes > reset_bytes && !stats.tx_failures);
    assert(stats.tx_max_us == 999000);
    puts("PASS  registered ESP Spinel reset purges stale RX and reopens CDC on attempt three");

    disconnect();
    failures = 5;
    if (!setjmp(parked)) {
        reset();
        assert(false); // The exhausted transport must park instead of reporting success.
    }
    usb_rcp_get_stats(&stats);
    assert(stats.halted && stats.fault && !stats.ready && !restarts && !driver_open);
    assert(stats.recoveries == 1 && stats.recovery_attempts == 8 && !stats.rcp_restorations);
    assert(!strcmp(stats.halt_reason.reason, "USB recovery exhausted"));
    puts("PASS  five more failed CDC attempts halt the ESP Spinel reset callback");
}

void dispatch_input(const uint8_t *bytes, size_t len)
{
    assert(callbacks.data_cb(bytes, len, NULL));
}

void dispatch_disconnect(void)
{
    assert(used);
    disconnect();
}

// Keep the simulated halt jump on the C side of the callbacks.
static bool startup_query;

static void check_startup_halt(bool rx)
{
    usb_rcp_stats_t stats;
    usb_rcp_get_stats(&stats);
    assert(startup_query && stats.halted && !stats.ready && stats.fault && !restarts);
    assert(stats.disconnects == 1 && !stats.recoveries);
    assert(!strcmp(stats.halt_reason.reason, rx ? "Spinel startup RX failed" : "Spinel startup TX failed"));
    puts(rx ? "PASS  startup disconnect awaiting Spinel property reply parks under supervision"
            : "PASS  startup disconnect writing Spinel property query parks under supervision");
    exit(0);
}

esp_err_t dispatch_startup_tx(const void *buf, size_t length)
{
    if (!setjmp(parked)) return lab_usb_tx_guard(buf, length, false, &startup_query);
    check_startup_halt(false);
    abort();
}

esp_err_t dispatch_startup_result(esp_err_t err)
{
    if (!setjmp(parked)) return lab_usb_rx_result(err, startup_query);
    check_startup_halt(true);
    abort();
}

void dispatch_startup_fault(void) { disconnect(); }

// Trap the real CDC halt without unwinding through C++ Spinel frames.
// The SDK has already entered TerminateNow when this wrapper is invoked.
static unsigned losses;
static void lab_usb_lost(void) { ++losses; }
#include "lib/platform/exit_code.h"
#include "usb_exit.h"

static void dispatch_exit(uint8_t code, void *context)
{
    assert(otExitIsExiting() && context == &startup_query);
    if (!setjmp(parked)) {
        lab_usb_startup_exit(code, context);
        assert(!losses);
        return; // Unrelated SDK exits must retain their original status.
    }
    usb_rcp_stats_t stats;
    usb_rcp_get_stats(&stats);
    assert(startup_query && losses == 1 && stats.halted && stats.fault && !stats.ready);
    assert(!restarts && !stats.disconnects && !stats.tx_failures && !stats.recoveries && driver_open);
    assert(!strcmp(stats.halt_reason.reason, "Spinel startup failed"));
    assert(stats.halt_reason.code == ESP_FAIL);
    assert(code == OT_EXIT_FAILURE || code == OT_EXIT_RADIO_SPINEL_INCOMPATIBLE);
    printf("PASS  supervised Spinel startup exit %u with CDC still open\n", (unsigned)code);
    exit(0);
}

void dispatch_guard_startup(void)
{
    assert(!startup_query && !otExitIsExiting());
    otExitSetHandler(dispatch_exit, &startup_query);
}
