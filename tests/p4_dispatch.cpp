#include <cassert>
#include <cstring>
#include <initializer_list>
#include <chrono>
#include <vector>
#include <openthread/logging.h>
#include "lib/spinel/spinel_driver.hpp"
#include "esp_radio_spinel_custom.hpp"
#include "usb_recovery.h"
#include "usb_notice.h"
#include "lib/platform/exit_code.h"

extern "C" void dispatch_test(void (*reset)(), void (*bind_handler)(), void (*send_frame)());
extern "C" uint64_t otPlatTimeGet(void)
{
    using namespace std::chrono;
    return duration_cast<microseconds>(steady_clock::now().time_since_epoch()).count();
}
extern "C" otLogLevel otLoggingGetLevel(void) { return OT_LOG_LEVEL_NONE; }
extern "C" void otLogPlatArgs(otLogLevel, const char *, const char *, va_list) {}
extern "C" void otLogCritPlat(const char *format, ...)
{
    va_list args;
    va_start(args, format);
    vfprintf(stderr, format, args);
    va_end(args);
}
extern "C" const char *otThreadErrorToString(otError) { return "test"; }
extern "C" void dispatch_input(const uint8_t *, size_t);
extern "C" void dispatch_disconnect(void);
extern "C" void dispatch_expect_reset(void (*)(const void *, size_t, esp_err_t));
extern "C" void dispatch_tx_failure(void (*reset)());
extern "C" esp_err_t dispatch_startup_tx(const void *, size_t);
extern "C" esp_err_t dispatch_startup_result(esp_err_t);
extern "C" void dispatch_startup_fault(void);
extern "C" void dispatch_guard_startup(void);
int wake_writer = -1;
static unsigned queries, resets;
static bool respond;

static std::vector<uint8_t> encode(const std::vector<uint8_t> &bytes)
{
    ot::Spinel::FrameBuffer<4096> buffer;
    buffer.Clear();
    ot::Hdlc::Encoder encoder(buffer);
    assert(encoder.BeginFrame() == OT_ERROR_NONE);
    assert(encoder.Encode(bytes.data(), bytes.size()) == OT_ERROR_NONE);
    assert(encoder.EndFrame() == OT_ERROR_NONE);
    return {buffer.GetFrame(), buffer.GetFrame() + buffer.GetLength()};
}

static void hdlc(std::initializer_list<uint8_t> bytes, const void *expected = nullptr, size_t size = 0)
{
    auto frame = encode(bytes);
    if (expected) {
        assert(size == frame.size() && !memcmp(expected, frame.data(), size));
        return;
    }
    dispatch_input(frame.data(), frame.size());
    uint64_t one = 1;
    assert(write(wake_writer, &one, sizeof(one)) == sizeof(one));
}

static void recover()
{
    lab_usb_notice_begin();
    lab_usb_recover();
}

// Read through the same observer as the SDK. Every byte, including invalid
// HDLC, must reach the consumer unchanged.
static void observe(const uint8_t *data, size_t size, bool seen)
{
    dispatch_input(data, size);
    std::vector<uint8_t> out(size);
    size_t received = 0;
    assert(lab_usb_rx(out.data(), size, &received) == ESP_OK);
    assert(received == size && !memcmp(data, out.data(), size));
    assert(lab_usb_notice_seen() == seen);
}

static void notice_test()
{
    auto valid = encode({0x80, SPINEL_CMD_PROP_VALUE_IS, SPINEL_PROP_LAST_STATUS, SPINEL_STATUS_RESET_SOFTWARE});
    observe(valid.data(), valid.size(), false); // no recovery pending
    lab_usb_notice_begin();
    auto bad = valid;
    bad[4] ^= 1; // another valid reset status with the wrong CRC
    observe(bad.data(), bad.size(), false);
    auto reject = [](std::vector<uint8_t> payload) {
        auto frame = encode(payload);
        observe(frame.data(), frame.size(), false);
    };
    reject({0x81, 6, 0, 114}); // nonzero transaction ID
    reject({0x90, 6, 0, 114}); // other interface
    reject({0x80, 7, 0, 114}); // different command
    reject({0x80, 6, 1, 114}); // unrelated property
    reject({0x80, 6, 0, 111}); // outside reset range
    reject({0x80, 6, 0, 0x80, 1});
    reject({0x80, 6, 0, 114, 0});
    std::vector<uint8_t> oversized = {0x80, 6, 0, 114};
    oversized.resize(2500);
    reject(oversized);
    observe(valid.data(), valid.size() - 1, false);
    lab_usb_notice_begin();
    observe(&valid.back(), 1, false); // old frame's terminating flag
    for (unsigned status = 112; status <= 127; ++status) {
        lab_usb_notice_begin();
        assert(!lab_usb_notice_seen());
        auto frame = encode({0x80, 6, 0, static_cast<uint8_t>(status)});
        for (size_t i = 0; i < frame.size(); ++i)
            observe(&frame[i], 1, i + 1 == frame.size());
        observe(bad.data(), bad.size(), true); // latch until the next recovery
    }
    puts("PASS  USB observer preserves HDLC and accepts only fresh complete reset notices");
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
    auto result = dispatch_startup_tx(frame, size);
    if (result != ESP_OK) {
        // The initial software reset must fail on the disconnected endpoint.
        assert(!queries);
        hdlc({SPINEL_HEADER_FLAG, SPINEL_CMD_RESET, SPINEL_RESET_STACK}, frame, size);
        return result;
    }
    constexpr uint8_t tid = SPINEL_HEADER_FLAG | 1, reply = SPINEL_CMD_PROP_VALUE_IS;
    const uint8_t keys[] = {SPINEL_PROP_PROTOCOL_VERSION, SPINEL_PROP_NCP_VERSION, SPINEL_PROP_CAPS};
    assert(respond && resets == 1 && queries < 3 && lab_usb_notice_seen());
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
    assert(!lab_usb_notice_seen());
    puts("reopened but no fresh reset notification");
}

static bool lose_write, unguarded, silent_query, incompatible, unrelated;

static esp_err_t startup_write(const void *frame, size_t size)
{
    if (!resets) {
        hdlc({SPINEL_HEADER_FLAG, SPINEL_CMD_RESET, SPINEL_RESET_STACK}, frame, size);
        assert(dispatch_startup_tx(frame, size) == ESP_OK);
        ++resets;
        reset_notice();
        return ESP_OK;
    }
    assert(resets == 1 && !queries++);
    hdlc({SPINEL_HEADER_FLAG | 1, SPINEL_CMD_PROP_VALUE_GET, SPINEL_PROP_PROTOCOL_VERSION}, frame, size);
    if (lose_write) dispatch_startup_fault();
    esp_err_t result = unguarded ? usb_rcp_transport_tx(frame, size) : dispatch_startup_tx(frame, size);
    if (silent_query || incompatible || unrelated) {
        assert(result == ESP_OK);
        if (unrelated) otExitNow(OT_EXIT_INVALID_ARGUMENTS);
        if (incompatible)
            hdlc({SPINEL_HEADER_FLAG | 1, SPINEL_CMD_PROP_VALUE_IS, SPINEL_PROP_PROTOCOL_VERSION,
                  SPINEL_PROTOCOL_VERSION_THREAD_MAJOR + 1, SPINEL_PROTOCOL_VERSION_THREAD_MINOR});
        return result;
    }
    if (!lose_write) {
        assert(result == ESP_OK);
        dispatch_startup_fault();
        uint64_t one = 1;
        assert(write(wake_writer, &one, sizeof(one)) == sizeof(one));
    }
    return result;
}

static esp_err_t startup_read(void *buf, size_t length, size_t *received)
{
    auto err = lab_usb_rx(buf, length, received);
    return unguarded ? err : dispatch_startup_result(err);
}

int main(int argc, char **argv)
{
    static esp::radio_spinel::CustomSpinelInterface radio;
    if (argc == 2 && !strncmp(argv[1], "startup-", 8)) {
        lose_write = !strncmp(argv[1]+8, "tx", 2);
        silent_query = !strncmp(argv[1] + 8, "silent", 6);
        incompatible = !strncmp(argv[1] + 8, "incompatible", 12);
        unrelated = !strcmp(argv[1], "startup-unrelated");
        bool control = strstr(argv[1], "-control") != nullptr;
        // For silent and incompatible radios, both cases use the existing
        // TX and RX guards. Vary only the OT fatal-exit handler.
        unguarded = control && !silent_query && !incompatible;
        if (!control) dispatch_guard_startup();
        if (!strcmp(argv[1], "startup-before-query")) otExitNow(OT_EXIT_FAILURE);
        assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
        assert(radio.Enable({startup_write, startup_read, CONFIG_P4_ZBT2_BAUDRATE}) == ESP_OK);
        ot::Spinel::SpinelDriver driver;
        const spinel_iid_t iid = 0;
        driver.Init(radio, true, &iid, 1);
        abort();
    }
    const esp_openthread_transport_config_t transport = {
        argc == 1 ? usb_rcp_transport_tx : transmit, argc == 1 ? lab_usb_rx : startup_read, CONFIG_P4_ZBT2_BAUDRATE
    };
    assert(radio.Enable(transport) == ESP_OK);
    if (argc == 2) {
        assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
        if (!strcmp(argv[1], "notice")) {
            notice_test();
            assert(radio.Disable() == ESP_OK);
            close(wake_writer);
            return 0;
        }
        reset_notice(); // a complete but stale HDLC frame must be purged
        dispatch_disconnect();
        radio.RegisterRcpFailureHandler(recover);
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
        dispatch_guard_startup();
        driver.SetCoprocessorResetFailureCallback(failed, nullptr);
        const spinel_iid_t iid = 0;
        assert(driver.Init(radio, true, &iid, 1) == OT_COPROCESSOR_RCP);
        otExitSetHandler(nullptr, nullptr);
        assert(!otExitIsExiting());
        assert(!strcmp(argv[1], "fresh") && queries == 3 && !strcmp(driver.GetVersion(), "rcp"));
        puts("PASS  Spinel startup after CDC recovery and fresh HDLC reset notification");
        radio.Deinit();
    } else {
        dispatch_test(
            [] { assert(radio.HardwareReset() == OT_ERROR_NONE); },
            [] { radio.RegisterRcpFailureHandler(recover); },
            [] {
                const uint8_t frame[] = {0x81, 0x02, 0x01};
                assert(radio.SendFrame(frame, sizeof(frame)) == OT_ERROR_NONE);
            });
    }
    assert(radio.Disable() == ESP_OK);
    close(wake_writer);
}
