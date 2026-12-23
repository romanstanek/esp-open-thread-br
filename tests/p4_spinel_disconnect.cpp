// Reuse the scripted RCP for replies. Send every outbound Spinel command
// through the ESP custom HDLC adapter and pinned transport with fake CDC.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wreturn-type"
#define main standalone_live_main
#include "spinel_live.cpp"
#undef main
#pragma GCC diagnostic pop
#include "esp_radio_spinel_custom.hpp"
#include "usb_rcp_transport.h"

extern "C" void unplug(void);
extern "C" void reopen(void);
extern "C" esp_err_t guarded_write(const void *, size_t, bool, bool);
int wake_writer = -1;

enum class Mode { Healthy, Reset, Restore, Unguarded };
static Mode mode;
static bool quarantine, injected;
static esp::radio_spinel::CustomSpinelInterface adapter;

static esp_err_t transmit(const void *data, size_t length)
{
    if (mode == Mode::Unguarded) return usb_rcp_transport_tx(data, length);
    return guarded_write(data, length, quarantine, mode == Mode::Restore && injected);
}

class Bridge final : public SpinelInterface {
public:
    LiveRcp rcp;
    unsigned fallbacks = 0;

    otError Init(ReceiveFrameCallback cb, void *ctx, RxFrameBuffer &buffer) override
    {
        return rcp.Init(cb, ctx, buffer);
    }

    otError SendFrame(const uint8_t *frame, uint16_t length) override
    {
        assert(length >= 3);
        if (quarantine && !injected && mode != Mode::Healthy &&
            ((mode == Mode::Reset && IsSpinelResetCommand(frame, length)) ||
             (mode != Mode::Reset && frame[1] == SPINEL_CMD_PROP_VALUE_SET &&
              frame[2] == SPINEL_PROP_PHY_ENABLED))) {
            assert(rcp.resets == (mode == Mode::Reset ? 1u : 2u));
            injected = true;
            unplug();
        }
        otError err = adapter.SendFrame(frame, length);
        if (err == OT_ERROR_NONE) return rcp.SendFrame(frame, length);
        assert(injected && err == OT_ERROR_FAILED);
        assert(mode == Mode::Reset || mode == Mode::Unguarded);
        return err;
    }

    void Process(const void *context) override
    {
        unplug();
        // The first failure must still return to the normal recovery path.
        const uint8_t get[] = {0x81, SPINEL_CMD_PROP_VALUE_GET, SPINEL_PROP_PHY_ENABLED};
        assert(adapter.SendFrame(get, sizeof get) == OT_ERROR_FAILED);
        quarantine = true;
        reopen();
        rcp.Process(context);
    }

    otError HardwareReset() override
    {
        assert(mode == Mode::Reset && injected && !fallbacks);
        ++fallbacks;
        assert(adapter.HardwareReset() == OT_ERROR_NONE);
        assert(usb_rcp_get_link_state().ready);
        // The registered recovery handler wrote its own HDLC stack reset.
        const uint8_t reset[] = {SPINEL_HEADER_FLAG, SPINEL_CMD_RESET, SPINEL_RESET_STACK};
        return rcp.SendFrame(reset, sizeof reset);
    }

    otError WaitForFrame(uint64_t timeout) override { return rcp.WaitForFrame(timeout); }
    void Deinit() override {}
    void UpdateFdSet(void *) override {}
    uint32_t GetBusSpeed() const override { return 0; }
    const otRcpInterfaceMetrics *GetRcpInterfaceMetrics() const override { return nullptr; }
};

int main(int argc, char **argv)
{
    assert(argc == 2);
    if (!strcmp(argv[1], "reset")) mode = Mode::Reset;
    else if (!strcmp(argv[1], "restore")) mode = Mode::Restore;
    else if (!strcmp(argv[1], "unguarded")) mode = Mode::Unguarded;
    else assert(!strcmp(argv[1], "healthy"));

    assert(usb_rcp_start() == ESP_OK && usb_rcp_wait_ready() == ESP_OK);
    const esp_openthread_transport_config_t transport = {
        transmit, usb_rcp_transport_rx, CONFIG_P4_ZBT2_BAUDRATE
    };
    assert(adapter.Enable(transport) == ESP_OK);
    adapter.RegisterRcpFailureHandler(reopen);
    Bridge bridge;
    SpinelDriver driver;
    static RadioSpinel radio;
    const spinel_iid_t iid = 0;
    assert(driver.Init(bridge, true, &iid, 1) == OT_COPROCESSOR_RCP);
    radio.Init(false, true, &driver, OT_RADIO_CAPS_ACK_TIMEOUT, true);
    assert(radio.Enable(nullptr) == OT_ERROR_NONE);
    assert(radio.Receive(20) == OT_ERROR_NONE);
    radio.SetTimeSyncState(true);
    driver.Process(nullptr);
    radio.Process(nullptr);
    assert(mode == Mode::Healthy || mode == Mode::Reset);
    assert(bridge.fallbacks == (mode == Mode::Reset ? 1u : 0u));
    assert(radio.GetRadioSpinelMetrics().mRcpRestorationCount == 1);
    assert(bridge.rcp.phy && bridge.rcp.channel == 20 && bridge.rcp.raw);
    int8_t power = 0;
    assert(radio.GetTransmitPower(power) == OT_ERROR_NONE && power == -7);
    assert(adapter.Disable() == ESP_OK);
    close(wake_writer);
    puts(mode == Mode::Reset ? "PASS  disconnected software reset reaches CDC hardware fallback"
                             : "PASS  healthy CDC reopen restores receive and power query");
}
