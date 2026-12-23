// Real OpenThread Spinel startup with a virtual clock and a scripted RCP.
#include <cassert>
#include <cstdio>
#include <cstring>
#include <openthread/logging.h>
#include <openthread/platform/time.h>
#include "lib/spinel/spinel_driver.hpp"

using namespace ot::Spinel;
static uint64_t now;
extern "C" uint64_t otPlatTimeGet(void) { return now; }
extern "C" otLogLevel otLoggingGetLevel(void) { return OT_LOG_LEVEL_NONE; }
extern "C" void otLogPlatArgs(otLogLevel, const char *, const char *, va_list) {}
extern "C" void otLogCritPlat(const char *, ...) {}
extern "C" const char *otThreadErrorToString(otError) { return "test"; }

enum Scenario { Software, Hardware, Silent };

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
        assert(mode != Software && commands == 1 && !hardware && !pending && now == 2000000);
        hardware = pending = true;
        return OT_ERROR_NONE; // The reset pin was exercised. A notification still has to arrive.
    }

    otError WaitForFrame(uint64_t timeout) override
    {
        assert(pending && timeout == 2000000);
        pending = false;
        if (commands == 1 && (mode == Silent || (mode == Hardware && !hardware))) {
            now += timeout;
            return OT_ERROR_RESPONSE_TIMEOUT;
        }

        // Each constant here fits in a one-byte Spinel packed integer.
        constexpr uint8_t reply = SPINEL_CMD_PROP_VALUE_IS;
        constexpr uint8_t tid = SPINEL_HEADER_FLAG | 1;
        const uint8_t reset[] = {SPINEL_HEADER_FLAG, reply, SPINEL_PROP_LAST_STATUS,
                                 uint8_t(hardware ? SPINEL_STATUS_RESET_EXTERNAL : SPINEL_STATUS_RESET_SOFTWARE)};
        const uint8_t protocol[] = {tid, reply, SPINEL_PROP_PROTOCOL_VERSION,
                                    SPINEL_PROTOCOL_VERSION_THREAD_MAJOR, SPINEL_PROTOCOL_VERSION_THREAD_MINOR};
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

static void reset_failed(void *context)
{
    auto &rcp = *static_cast<FakeRcp *>(context);
    assert(rcp.mode == Silent && rcp.hardware && rcp.commands == 1 && !rcp.pending && now == 4000000);
    puts("reset failure callback");
}

int main(int argc, char **argv)
{
    assert(argc == 2 && (!strcmp(argv[1], "software") || !strcmp(argv[1], "hardware") || !strcmp(argv[1], "silent")));
    Scenario mode = !strcmp(argv[1], "software") ? Software : !strcmp(argv[1], "hardware") ? Hardware : Silent;
    FakeRcp rcp(mode);
    SpinelDriver driver;
    driver.SetCoprocessorResetFailureCallback(reset_failed, &rcp);
    const spinel_iid_t iid = 0;
    auto type = driver.Init(rcp, true, &iid, 1);
    assert(type == OT_COPROCESSOR_RCP);
    assert(mode != Silent && rcp.commands == 4 && !rcp.pending && !strcmp(driver.GetVersion(), "rcp"));
    assert(rcp.hardware == (mode == Hardware) && now == (rcp.hardware ? 2000000u : 0u));
    printf("PASS  SpinelDriver.Init via %s reset\n", argv[1]);
}
