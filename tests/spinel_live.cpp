// Drive the pinned single-PAN radio through a live reset, without a USB device.
#include <cassert>
#include <cstdio>
#include <cstring>
#include <openthread/link.h>
#include <openthread/logging.h>
#include <openthread/platform/time.h>
#include "lib/spinel/radio_spinel.hpp"
#include "mac/mac_frame.hpp"

using namespace ot::Spinel;
extern "C" uint64_t otPlatTimeGet(void) { return 100; }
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

// No encrypted data transmission in this receive-only fixture.
extern "C" uint32_t otLinkGetFrameCounter(otInstance *) { abort(); }
namespace ot::Mac {
Error Frame::ParseInfo::ParseFrom(const Frame &, ParseMode) { abort(); }
void TxFrame::ParseInfo::WriteKeyIndex(uint8_t) { abort(); }
void TxFrame::ParseInfo::WriteFrameCounter(uint32_t) { abort(); }
}

class LiveRcp final : public SpinelInterface {
public:
    otError Init(ReceiveFrameCallback cb, void *ctx, RxFrameBuffer &buffer) override
    {
        callback = cb;
        context = ctx;
        rx = &buffer;
        return OT_ERROR_NONE;
    }

    otError SendFrame(const uint8_t *frame, uint16_t length) override
    {
        assert(!pending && length >= 3 && length <= sizeof(reply));
        if (IsSpinelResetCommand(frame, length)) {
            assert(length == 3 && frame[2] == SPINEL_RESET_STACK);
            assert(resets == unsigned(reopened));
            resets++;
            reset(SPINEL_STATUS_RESET_SOFTWARE);
            return OT_ERROR_NONE;
        }
        uint8_t header;
        unsigned cmd, key;
        int offset = spinel_datatype_unpack(frame, length, "Cii", &header, &cmd, &key);
        assert(offset >= 3 && offset <= length && SPINEL_HEADER_GET_TID(header));
        assert(resets == 1 + unsigned(reopened && (!disabled || interrupt)));
        memcpy(reply, frame, length);
        reply[1] = SPINEL_CMD_PROP_VALUE_IS;
        if (cmd == SPINEL_CMD_PROP_VALUE_SET) {
            pending = length;
            switch (key) {
            case SPINEL_PROP_PHY_ENABLED:
                assert(!phy && length == offset + 1 && frame[offset] == 1);
                phy = true;
                break;
            case SPINEL_PROP_PHY_CHAN:
                assert(phy && !channel && length == offset + 1 && frame[offset] == 20);
                channel = frame[offset];
                break;
            case SPINEL_PROP_MAC_RAW_STREAM_ENABLED:
                assert(phy && channel == 20 && !raw && length == offset + 1 && frame[offset] == 1);
                raw = true;
                break;
            case SPINEL_PROP_MAC_15_4_PANID:
            case SPINEL_PROP_MAC_15_4_SADDR:
            case SPINEL_PROP_MAC_15_4_LADDR:
            case SPINEL_PROP_MAC_SRC_MATCH_SHORT_ADDRESSES:
            case SPINEL_PROP_MAC_SRC_MATCH_EXTENDED_ADDRESSES:
                assert(phy);
                break;
            default: assert(false);
            }
            return OT_ERROR_NONE;
        }

        assert(cmd == SPINEL_CMD_PROP_VALUE_GET);
        uint8_t *value = reply + offset;
        size_t size = sizeof(reply) - offset;
        int n = 0;
        switch (key) {
        case SPINEL_PROP_PROTOCOL_VERSION:
            n = spinel_datatype_pack(value, size, "ii", SPINEL_PROTOCOL_VERSION_THREAD_MAJOR,
                                     SPINEL_PROTOCOL_VERSION_THREAD_MINOR);
            break;
        case SPINEL_PROP_NCP_VERSION: n = spinel_datatype_pack(value, size, "U", "live-rcp"); break;
        case SPINEL_PROP_CAPS:
            n = spinel_datatype_pack(value, size, "ii", SPINEL_CAP_CONFIG_RADIO, SPINEL_CAP_MAC_RAW);
            break;
        case SPINEL_PROP_HWADDR: memset(value, 1, 8); n = 8; break;
        case SPINEL_PROP_RADIO_CAPS: n = spinel_datatype_pack(value, size, "i", OT_RADIO_CAPS_ACK_TIMEOUT); break;
        case SPINEL_PROP_PHY_RX_SENSITIVITY: n = spinel_datatype_pack(value, size, "c", -99); break;
        case SPINEL_PROP_RCP_TIMESTAMP:
            assert(length == offset + 8);
            n = spinel_datatype_pack(value, size, SPINEL_DATATYPE_UINT64_S, uint64_t(1234));
            break;
        case SPINEL_PROP_PHY_TX_POWER:
            assert(reopened || interrupt);
            if (disabled) assert(phy == (reopened && interrupt) && !channel && !raw);
            else assert(phy && channel == 20 && raw);
            powerReads++;
            // A lost reply must not become the result of the retry.
            n = spinel_datatype_pack(value, size, "c", reopened ? -7 : -12);
            break;
        default: assert(false);
        }
        assert(n > 0 && size_t(n) <= size);
        pending = offset + n;
        return OT_ERROR_NONE;
    }

    otError WaitForFrame(uint64_t timeout) override
    {
        assert(timeout && pending);
        if (interrupt && powerReads == 1 && !reopened) {
            assert(disabled ? (!phy && !channel && !raw) : (raw && phy && channel == 20));
            pending = 0;
            reopened = true;
            if (!reset_in_get) return OT_ERROR_RESPONSE_TIMEOUT;
            // A power cycle can also replace the outstanding reply with
            // an unsolicited reset notification on this same read.
            reset(SPINEL_STATUS_RESET_POWER_ON);
        }
        deliver();
        return OT_ERROR_NONE;
    }

    void Process(const void *) override
    {
        // One unsolicited reset arrives on the reopened stream, outside WaitForFrame.
        assert(!reopened && !pending && raw == !disabled);
        reopened = true;
        reset(SPINEL_STATUS_RESET_POWER_ON);
        deliver();
    }

    otError HardwareReset() override { abort(); }
    void Deinit() override {}
    void UpdateFdSet(void *) override {}
    uint32_t GetBusSpeed() const override { return 0; }
    const otRcpInterfaceMetrics *GetRcpInterfaceMetrics() const override { return nullptr; }

    bool interrupt = false, reset_in_get = false;
    bool disabled = false, reopened = false, phy = false, raw = false;
    unsigned resets = 0, channel = 0, powerReads = 0;

private:
    void reset(unsigned status)
    {
        phy = raw = false;
        channel = 0;
        pending = spinel_datatype_pack(reply, sizeof(reply), "Ciii", SPINEL_HEADER_FLAG,
                                       SPINEL_CMD_PROP_VALUE_IS, SPINEL_PROP_LAST_STATUS, status);
        assert(pending == 4);
    }

    void deliver()
    {
        for (int i = 0; i < pending; i++) assert(rx->WriteByte(reply[i]) == OT_ERROR_NONE);
        pending = 0;
        callback(context);
    }

    uint8_t reply[64];
    int pending = 0;
    ReceiveFrameCallback callback = nullptr;
    void *context = nullptr;
    RxFrameBuffer *rx = nullptr;
};

int main(int argc, char **argv)
{
    LiveRcp rcp;
    assert(argc == 1 || argc == 2);
    if (argc == 2) {
        bool idle_timeout = !strcmp(argv[1], "--idle-timeout");
        rcp.disabled = idle_timeout || !strcmp(argv[1], "--disabled");
        rcp.reset_in_get = !strcmp(argv[1], "--reset-in-get");
        rcp.interrupt = idle_timeout || rcp.reset_in_get || !strcmp(argv[1], "--timeout-in-get");
        assert(rcp.disabled || rcp.interrupt);
    }
    SpinelDriver driver;
    static RadioSpinel radio;
    const spinel_iid_t iid = 0;
    assert(driver.Init(rcp, true, &iid, 1) == OT_COPROCESSOR_RCP);
    radio.Init(false, true, &driver, OT_RADIO_CAPS_ACK_TIMEOUT, true);
    if (rcp.disabled && rcp.interrupt) {
        int8_t power = 0;
        assert(radio.GetState() == OT_RADIO_STATE_DISABLED && !rcp.phy);
        assert(radio.GetTransmitPower(power) == OT_ERROR_NONE && power == -7);
        const auto &metrics = radio.GetRadioSpinelMetrics();
        assert(rcp.resets == 2 && rcp.powerReads == 2);
        assert(metrics.mRcpTimeoutCount == 1 && metrics.mRcpRestorationCount == 1);
        // The pinned driver's recovery explicitly enables the PHY before
        // restoring the host-side disabled state. Raw receive stays off.
        assert(radio.GetState() == OT_RADIO_STATE_DISABLED && rcp.phy && !rcp.raw && !rcp.channel);
        puts("PASS  idle Spinel timeout retries the GET with PHY enabled but raw receive off");
        return 0;
    }
    if (rcp.disabled) {
        // On a disabled radio LAST_STATUS only marks the RCP ready.
        // A live GET must not bring up the PHY or change receive state.
        assert(radio.GetState() == OT_RADIO_STATE_DISABLED);
        driver.Process(nullptr);
        radio.Process(nullptr);
        int8_t power = 0;
        assert(radio.GetTransmitPower(power) == OT_ERROR_NONE && power == -7);
        assert(radio.GetState() == OT_RADIO_STATE_DISABLED && !rcp.phy && !rcp.raw);
        assert(rcp.powerReads == 1 && rcp.resets == 1);
        assert(!radio.GetRadioSpinelMetrics().mRcpRestorationCount);
        puts("PASS  idle Spinel reset permits a fresh power read without enabling the radio");
        return 0;
    }
    assert(radio.Enable(nullptr) == OT_ERROR_NONE);
    assert(radio.Receive(20) == OT_ERROR_NONE);
    radio.SetTimeSyncState(true);
    assert(radio.GetState() == OT_RADIO_STATE_RECEIVE && rcp.phy && rcp.channel == 20 && rcp.raw);
    const auto &metrics = radio.GetRadioSpinelMetrics();
    assert(rcp.resets == 1 && !metrics.mRcpUnexpectedResetCount && !metrics.mRcpRestorationCount);

    if (rcp.interrupt) {
        int8_t power = 0;
        assert(radio.GetTransmitPower(power) == OT_ERROR_NONE && power == -7);
        assert(rcp.powerReads == 2 && rcp.resets == 2 && metrics.mRcpRestorationCount == 1);
        assert(metrics.mRcpTimeoutCount == !rcp.reset_in_get);
        assert(metrics.mRcpUnexpectedResetCount == rcp.reset_in_get);
        assert(!metrics.mSpinelParseErrorCount && radio.GetState() == OT_RADIO_STATE_RECEIVE);
        assert(rcp.phy && rcp.channel == 20 && rcp.raw);
        power = 0;
        assert(radio.GetTransmitPower(power) == OT_ERROR_NONE && power == -7);
        assert(rcp.powerReads == 3 && rcp.resets == 2 && metrics.mRcpRestorationCount == 1);
        printf("PASS  in-flight %s restores receive and retries the power GET before returning success\n",
               rcp.reset_in_get ? "reset" : "timeout");
        return 0;
    }

    // Same sequencing as ESP-IDF's esp_openthread_radio_process().
    driver.Process(nullptr);
    assert(metrics.mRcpUnexpectedResetCount == 1 && !metrics.mRcpRestorationCount);
    assert(!rcp.phy && !rcp.channel && !rcp.raw);
    radio.Process(nullptr);
    assert(radio.GetNow() == 1234);
    assert(rcp.resets == 2 && metrics.mRcpRestorationCount == 1 && !metrics.mRcpTimeoutCount);
    assert(radio.GetState() == OT_RADIO_STATE_RECEIVE && rcp.phy && rcp.channel == 20 && rcp.raw);
    int8_t power = 0;
    assert(!rcp.powerReads && radio.GetTransmitPower(power) == OT_ERROR_NONE);
    assert(power == -7 && rcp.powerReads == 1 && rcp.resets == 2);
    puts("PASS  live Spinel reset restores PHY, channel 20 and raw receive before a fresh power query");
}
