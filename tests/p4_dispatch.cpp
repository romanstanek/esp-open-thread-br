#include <cassert>
#include <cstring>
#include <initializer_list>
#include <chrono>
#include <openthread/logging.h>
#include "lib/spinel/spinel_driver.hpp"
#include "esp_radio_spinel_custom.hpp"
#include "usb_recovery.h"

extern "C" void dispatch_test(void (*reset)(), void (*bind_handler)(), void (*send_frame)());
extern "C" uint64_t otPlatTimeGet(void)
{
    using namespace std::chrono;
    return duration_cast<microseconds>(steady_clock::now().time_since_epoch()).count();
}
extern "C" otLogLevel otLoggingGetLevel(void) { return OT_LOG_LEVEL_NONE; }
extern "C" void otLogPlatArgs(otLogLevel, const char *, const char *, va_list) {}
extern "C" void otLogCritPlat(const char *, ...) {}
extern "C" const char *otThreadErrorToString(otError) { return "test"; }
extern "C" void dispatch_input(const uint8_t *, size_t);
extern "C" void dispatch_disconnect(void);
extern "C" void dispatch_expect_reset(void (*)(const void *, size_t, esp_err_t));
extern "C" void dispatch_tx_failure(void (*reset)());
int wake_writer = -1;
static unsigned queries, resets;
static bool respond;

static void hdlc(std::initializer_list<uint8_t> bytes, const void *expected = nullptr, size_t size = 0)
{
    ot::Spinel::FrameBuffer<128> buffer;
    buffer.Clear();
    ot::Hdlc::Encoder encoder(buffer);
    assert(encoder.BeginFrame() == OT_ERROR_NONE);
    assert(encoder.Encode(bytes.begin(), bytes.size()) == OT_ERROR_NONE);
    assert(encoder.EndFrame() == OT_ERROR_NONE);
    if (expected) {
        assert(size == buffer.GetLength() && !memcmp(expected, buffer.GetFrame(), size));
        return;
    }
    dispatch_input(buffer.GetFrame(), buffer.GetLength());
    uint64_t one = 1;
    assert(write(wake_writer, &one, sizeof(one)) == sizeof(one));
}

static void reset_notice()
{
    hdlc({SPINEL_HEADER_FLAG, SPINEL_CMD_PROP_VALUE_IS, SPINEL_PROP_LAST_STATUS, SPINEL_STATUS_RESET_EXTERNAL});
}

// A newly opened CDC handle does not imply a radio reset. Validate the
// complete post-reopen wire frame with the pinned OpenThread HDLC encoder.
static void check_reset(const void *frame, size_t size, esp_err_t result)
{
    assert(!queries && !resets);
    hdlc({SPINEL_HEADER_FLAG, SPINEL_CMD_RESET, SPINEL_RESET_STACK}, frame, size);
    resets++;
    if (respond && result == ESP_OK)
        hdlc({SPINEL_HEADER_FLAG, SPINEL_CMD_PROP_VALUE_IS, SPINEL_PROP_LAST_STATUS, SPINEL_STATUS_RESET_SOFTWARE});
}

// Simulate an RCP that responds to the three startup queries in order.
static esp_err_t transmit(const void *frame, size_t size)
{
    auto result = usb_rcp_transport_tx(frame, size);
    if (result != ESP_OK) {
        // The initial software reset must fail on the disconnected endpoint.
        assert(!queries);
        hdlc({SPINEL_HEADER_FLAG, SPINEL_CMD_RESET, SPINEL_RESET_STACK}, frame, size);
        return result;
    }
    constexpr uint8_t tid = SPINEL_HEADER_FLAG | 1, reply = SPINEL_CMD_PROP_VALUE_IS;
    const uint8_t keys[] = {SPINEL_PROP_PROTOCOL_VERSION, SPINEL_PROP_NCP_VERSION, SPINEL_PROP_CAPS};
    assert(respond && resets == 1 && queries < 3);
    hdlc({tid, SPINEL_CMD_PROP_VALUE_GET, keys[queries]}, frame, size);
    switch (++queries) {
    case 1: hdlc({tid, reply, SPINEL_PROP_PROTOCOL_VERSION, SPINEL_PROTOCOL_VERSION_THREAD_MAJOR,
                     SPINEL_PROTOCOL_VERSION_THREAD_MINOR}); break;
    case 2: hdlc({tid, reply, SPINEL_PROP_NCP_VERSION, 'r', 'c', 'p', 0}); break;
    case 3: hdlc({tid, reply, SPINEL_PROP_CAPS, SPINEL_CAP_CONFIG_RADIO}); break;
    default: assert(false);
    }
    return result;
}

static void failed(void *)
{
    usb_rcp_stats_t stats;
    usb_rcp_get_stats(&stats);
    assert(stats.ready && stats.recoveries == 1 && !queries && resets == 1 && !respond);
    assert(stats.tx_bytes == 7 && !stats.tx_failures);
    puts("reopened but no fresh reset notification");
}

int main(int argc, char **argv)
{
    static esp::radio_spinel::CustomSpinelInterface radio;
    const esp_openthread_transport_config_t transport = {
        argc == 1 ? usb_rcp_transport_tx : transmit, usb_rcp_transport_rx, CONFIG_P4_ZBT2_BAUDRATE
    };
    assert(radio.Enable(transport) == ESP_OK);
    if (argc == 2) {
        assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
        reset_notice(); // a complete but stale HDLC frame must be purged
        dispatch_disconnect();
        radio.RegisterRcpFailureHandler(lab_usb_recover);
        dispatch_expect_reset(check_reset);
        if (!strcmp(argv[1], "tx-failure")) {
            dispatch_tx_failure([] { assert(radio.HardwareReset() == OT_ERROR_NONE); });
            assert(resets == 1 && !queries);
            assert(radio.Disable() == ESP_OK);
            close(wake_writer);
            return 0;
        }
        respond = !strcmp(argv[1], "fresh");
        assert(respond || !strcmp(argv[1], "silent"));
        ot::Spinel::SpinelDriver driver;
        driver.SetCoprocessorResetFailureCallback(failed, nullptr);
        const spinel_iid_t iid = 0;
        assert(driver.Init(radio, true, &iid, 1) == OT_COPROCESSOR_RCP);
        assert(!strcmp(argv[1], "fresh") && queries == 3 && !strcmp(driver.GetVersion(), "rcp"));
        puts("PASS  Spinel startup after CDC recovery and fresh HDLC reset notification");
        radio.Deinit();
    } else {
        dispatch_test(
            [] { assert(radio.HardwareReset() == OT_ERROR_NONE); },
            [] { radio.RegisterRcpFailureHandler(lab_usb_recover); },
            [] {
                const uint8_t frame[] = {0x81, 0x02, 0x01};
                assert(radio.SendFrame(frame, sizeof(frame)) == OT_ERROR_NONE);
            });
    }
    assert(radio.Disable() == ESP_OK);
    close(wake_writer);
}
