// Real OpenThread Spinel startup with a virtual clock and a scripted RCP.
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <openthread/logging.h>
#include <openthread/platform/time.h>
#include "lib/platform/exit_code.h"
#include "lib/spinel/spinel_driver.hpp"

using namespace ot::Spinel;
static uint64_t now;
extern "C" uint64_t otPlatTimeGet(void) { return now; }
extern "C" otLogLevel otLoggingGetLevel(void) { return OT_LOG_LEVEL_NONE; }
extern "C" void otLogPlatArgs(otLogLevel, const char *, const char *, va_list) {}
extern "C" void otLogCritPlat(const char *, ...) {}
extern "C" const char *otThreadErrorToString(otError) { return "test"; }

enum Scenario { Software, Hardware, Silent, ProtocolSilent, ProtocolMismatch };

class FakeRcp final : public SpinelInterface {
public:
    explicit FakeRcp(Scenario mode) : mode(mode) {}

    otError Init(ReceiveFrameCallback cb, void *ctx, RxFrameBuffer &buffer) override
    {
        callback = cb;
        context = ctx;
        rx = &buffer;
        return OT_ERROR_NONE;
    }

    otError SendFrame(const uint8_t *frame, uint16_t length) override
    {
        assert(length == 3 && !pending);
        if (!commands) {
            assert(IsSpinelResetCommand(frame, length) && frame[2] == SPINEL_RESET_STACK);
        } else {
            const uint8_t keys[] = {SPINEL_PROP_PROTOCOL_VERSION, SPINEL_PROP_NCP_VERSION, SPINEL_PROP_CAPS};
            assert(commands <= 3 && frame[0] == (SPINEL_HEADER_FLAG | 1));
            assert(frame[1] == SPINEL_CMD_PROP_VALUE_GET && frame[2] == keys[commands - 1]);
        }
        commands++;
        pending = true;
        return OT_ERROR_NONE;
    }

    otError HardwareReset() override
    {
        assert((mode == Hardware || mode == Silent) && commands == 1 && !hardware && !pending && now == 2000000);
        hardware = pending = true;
        return OT_ERROR_NONE; // The reset pin was exercised. A notification still has to arrive.
    }

    otError WaitForFrame(uint64_t timeout) override
    {
        assert(pending && timeout == 2000000);
        pending = false;
        if ((commands == 1 && (mode == Silent || (mode == Hardware && !hardware))) ||
            (commands == 2 && mode == ProtocolSilent)) {
            now += timeout;
            return OT_ERROR_RESPONSE_TIMEOUT;
        }

        // Each constant here fits in a one-byte Spinel packed integer.
        constexpr uint8_t reply = SPINEL_CMD_PROP_VALUE_IS;
        constexpr uint8_t tid = SPINEL_HEADER_FLAG | 1;
        const uint8_t reset[] = {SPINEL_HEADER_FLAG, reply, SPINEL_PROP_LAST_STATUS,
                                 uint8_t(hardware ? SPINEL_STATUS_RESET_EXTERNAL : SPINEL_STATUS_RESET_SOFTWARE)};
        const uint8_t protocol[] = {tid, reply, SPINEL_PROP_PROTOCOL_VERSION,
                                    uint8_t(SPINEL_PROTOCOL_VERSION_THREAD_MAJOR + (mode == ProtocolMismatch)),
                                    SPINEL_PROTOCOL_VERSION_THREAD_MINOR};
        const uint8_t version[] = {tid, reply, SPINEL_PROP_NCP_VERSION, 'r', 'c', 'p', 0};
        const uint8_t caps[] = {tid, reply, SPINEL_PROP_CAPS, SPINEL_CAP_CONFIG_RADIO};
        switch (commands) {
        case 1: deliver(reset); break;
        case 2: deliver(protocol); break;
        case 3: deliver(version); break;
        case 4: deliver(caps); break;
        default: assert(false);
        }
        return OT_ERROR_NONE;
    }

    void Deinit() override {}
    void UpdateFdSet(void *) override {}
    void Process(const void *) override {}
    uint32_t GetBusSpeed() const override { return 0; }
    const otRcpInterfaceMetrics *GetRcpInterfaceMetrics() const override { return nullptr; }

    Scenario mode;
    unsigned commands = 0;
    bool hardware = false, pending = false;

private:
    template <size_t N> void deliver(const uint8_t (&bytes)[N])
    {
        for (uint8_t byte : bytes) assert(rx->WriteByte(byte) == OT_ERROR_NONE);
        callback(context);
    }

    ReceiveFrameCallback callback = nullptr;
    void *context = nullptr;
    RxFrameBuffer *rx = nullptr;
};

// Trap the production handler's terminal actions in this scenario's process.
// Use a non-millisecond tick so a raw delay in ticks also fails the test.
#define pdMS_TO_TICKS(ms) ((ms) / 10u)
#define portMAX_DELAY UINT32_MAX
enum Action { ReturnToDriver, Restart, Park };
enum Step { Initial, Disabled, Down, Delayed, Checked, Draining, Drained };
enum Console { Connected, TimedOut, Busy, Uninstalled };
static unsigned driver_checks, writes;
static Action action;
static bool incompatible, startup;
static uint64_t fault_start = 4000000;
static Step step;
static Console console;
#ifdef LAB_OTA
static bool faulted;
static void trial_uart_fault()
{
    assert(!faulted && step == Initial);
    faulted = true;
}
#endif
static void lab_disable()
{
#ifdef LAB_OTA
    assert(faulted);
#endif
    assert(step == Initial && now == fault_start);
    assert(otExitIsExiting() == startup);
    step = Disabled;
}
static void lab_link_down()
{
    assert(step == Disabled);
    step = Down;
}
static int64_t esp_timer_get_time() { return now; }
static void vTaskDelay(uint32_t ticks)
{
    if (ticks == portMAX_DELAY) {
        assert(action == Park && step == Checked && now == fault_start + 30000000);
        assert(driver_checks == 2 && writes == (console == Uninstalled ? 0u : 2u));
        static bool woke;
        if (!woke) {
            woke = true;
            return; // Even if the first delay returns, the owner must park again.
        }
        puts(incompatible ? "PASS  incompatible UART parked" : "PASS  silent UART parked");
        std::exit(0);
    }
    if (step == Down && now == fault_start) {
        assert(driver_checks == 1 && writes == (console == Uninstalled ? 0u : 1u));
        assert(ticks == pdMS_TO_TICKS(30000));
        now += (ticks - 1) * 10000ULL; // First tick elapsed immediately.
        return;
    }
    assert(step == Down && now == fault_start + 29990000 && ticks == 1);
    now += 10000;
    step = Delayed;
}
#ifdef LAB_OTA
static bool trial_uart_restart_allowed()
{
    assert(step == Delayed && now == fault_start + 30000000);
    step = Checked;
    return action == Restart;
}
#endif
static bool usb_serial_jtag_is_driver_installed()
{
    if (++driver_checks == 1) {
        assert(step == Down && now == fault_start);
    } else {
        assert(driver_checks == 2 && now == fault_start + 30000000);
#ifdef LAB_OTA
        assert(step == Checked);
#else
        assert(step == Delayed);
#endif
        if (action == Restart && console == Uninstalled) step = Drained;
    }
    return console != Uninstalled;
}
static int usb_serial_jtag_write_bytes(const void *data, size_t size, uint32_t ticks)
{
    assert(console != Uninstalled && !ticks && ++writes == driver_checks);
    const char *expected = writes == 1 && incompatible ? "UART RCP incompatible. Forwarding disabled. Waiting 30 seconds.\r\n"
                         : writes == 1 && startup ? "UART OpenThread startup failed. Forwarding disabled. Waiting 30 seconds.\r\n"
                         : writes == 1 ? "UART RCP reset failed. Forwarding disabled. Waiting 30 seconds.\r\n"
                         : action == Park ? "UART restart withheld. No confirmed running slot.\r\n"
                         : startup && incompatible ? "uart_restart start_us=0 elapsed_us=30000000\r\n"
                         : startup ? "uart_restart start_us=2000000 elapsed_us=30000000\r\n"
                         : "uart_restart start_us=4000000 elapsed_us=30000000\r\n";
    assert(size == strlen(expected) && !memcmp(data, expected, size));
    if (writes == 2 && action == Restart) step = console == Busy ? Drained : Draining;
    if (console == Busy) return 0;
    assert(fwrite(data, 1, size, stdout) == size);
    return static_cast<int>(size);
}
static int usb_serial_jtag_wait_tx_done(uint32_t ticks)
{
    assert(step == Draining && ticks == pdMS_TO_TICKS(50));
    step = Drained;
    if (console == TimedOut) now += ticks * 10000ULL;
    return console == TimedOut ? -1 : 0;
}
[[noreturn]] static void esp_restart()
{
    assert(action == Restart && step == Drained);
    assert(driver_checks == 2 && writes == (console == Uninstalled ? 0u : 2u));
    assert(now == fault_start + (console == TimedOut ? 30050000u : 30000000u));
    puts(incompatible ? "PASS  incompatible UART restarted" : "PASS  silent UART restarted");
    std::exit(0);
}
// The failure callback must never wait on stdio, even if the driver is absent.
#define puts(...) static_assert(false, "blocking fault output")
#define printf(...) static_assert(false, "blocking fault output")
#include "../main/uart_fault.h"
#undef printf
#undef puts

static void reset_failed(void *context)
{
    auto &rcp = *static_cast<FakeRcp *>(context);
    assert(rcp.mode == Silent && rcp.hardware && rcp.commands == 1 && !rcp.pending && now == 4000000);
    if (action == ReturnToDriver) puts("reset failure callback");
    else lab_uart_reset_failed();
}

int main(int argc, char **argv)
{
    bool stock = argc == 3 && !strcmp(argv[2], "--stock");
    assert(argc == 2 || stock);
    bool invalid_iid = !strcmp(argv[1], "invalid-iid");
    bool post_init = !strcmp(argv[1], "post-init");
    bool mismatch = !strcmp(argv[1], "protocol-mismatch") || !strcmp(argv[1], "protocol-mismatch-park");
    startup = mismatch || !strcmp(argv[1], "protocol-silent") || !strcmp(argv[1], "protocol-silent-park");
    incompatible = mismatch || !strcmp(argv[1], "incompatible") || !strcmp(argv[1], "incompatible-park");
    if (startup) {
        action = strstr(argv[1], "-park") ? Park : Restart;
        fault_start = mismatch ? 0 : 2000000;
    } else if (incompatible) action = !strcmp(argv[1], "incompatible") ? Restart : Park;
    else if (!strcmp(argv[1], "restart")) action = Restart;
    else if (!strcmp(argv[1], "busy")) { action = Restart; console = Busy; }
    else if (!strcmp(argv[1], "timeout")) { action = Restart; console = TimedOut; }
    else if (!strcmp(argv[1], "uninstalled")) { action = Restart; console = Uninstalled; }
#ifdef LAB_OTA
    else if (!strcmp(argv[1], "park")) action = Park;
    else if (!strcmp(argv[1], "park-busy")) { action = Park; console = Busy; }
    else if (!strcmp(argv[1], "park-uninstalled")) { action = Park; console = Uninstalled; }
#endif
    else assert(invalid_iid || post_init || !strcmp(argv[1], "software") || !strcmp(argv[1], "hardware") || !strcmp(argv[1], "silent"));
    Scenario mode = Software;
    if (startup) mode = mismatch ? ProtocolMismatch : ProtocolSilent;
    else if (!strcmp(argv[1], "hardware")) mode = Hardware;
    else if (!incompatible && !post_init && !invalid_iid && strcmp(argv[1], "software")) mode = Silent;
    FakeRcp rcp(mode);
    SpinelDriver driver;
    driver.SetCoprocessorResetFailureCallback(reset_failed, &rcp);
    const spinel_iid_t iid = 0;
    // Keep the unhandled reset exit as a negative control. The production
    // startup hook is cleared as soon as initialization succeeds.
    if (!stock && (action != ReturnToDriver || mode != Silent)) otExitSetHandler(lab_uart_startup_exit, nullptr);
    auto type = driver.Init(rcp, true, &iid, invalid_iid ? 0 : 1);
    otExitSetHandler(nullptr, nullptr);
    assert(!startup && !invalid_iid);
    assert(type == OT_COPROCESSOR_RCP);
    assert(mode != Silent && rcp.commands == 4 && !rcp.pending && !strcmp(driver.GetVersion(), "rcp"));
    assert(rcp.hardware == (mode == Hardware) && now == (rcp.hardware ? 2000000u : 0u));
    if (post_init) otExitNow(OT_EXIT_FAILURE);
    if (incompatible) {
        // The fake radio identifies itself correctly, but lacks the MAC_RAW
        // capability. Inject the IDF callback after the real driver handshake.
        assert(!driver.CoprocessorHasCap(SPINEL_CAP_MAC_RAW));
        now = 4000000;
        lab_uart_incompatible();
        assert(false);
    }
    printf("PASS  SpinelDriver.Init via %s reset\n", argv[1]);
}
