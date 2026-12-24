#include <mutex>
#include <openthread/dataset_ftd.h>
#include <openthread/thread_ftd.h>
#include "test_platform.h"
#include "test_util.h"
#include "instance/instance.hpp"

using namespace ot;

extern "C" void group_cycle(otInstance *, void (*)(const uint8_t *), void (*)(const uint8_t *),
                            void (*)(const uint8_t *, unsigned));
static Instance *instance;

extern "C" otRadioFrame *otPlatRadioGetTransmitBuffer(otInstance *)
{
    static otRadioFrame frame{};
    static uint8_t psdu[OT_RADIO_FRAME_MAX_SIZE];
    frame.mPsdu = psdu;
    return &frame;
}

static void Register(const uint8_t *bytes)
{
    Ip6::Address address;
    memcpy(address.mFields.m8, bytes, 16);
    auto &table = instance->Get<BackboneRouter::MulticastListenersTable>();
    SuccessOrQuit(table.Add(address, TimerMilli::GetNow() + 30000));
}

static void Unregister(const uint8_t *bytes)
{
    Ip6::Address address;
    memcpy(address.mFields.m8, bytes, 16);
    auto &table = instance->Get<BackboneRouter::MulticastListenersTable>();
    VerifyOrQuit(table.Count() == 1);
    table.Remove(address);
    VerifyOrQuit(table.Count() == 0);
}

static const uint8_t *inner;
static unsigned matched;
static bool Inspect(const Message &message)
{
    uint8_t data[48 + 56];
    if (message.GetType() == Message::kTypeIp6 && message.GetLength() == sizeof(data) &&
        otMessageRead(&message, 0, data, sizeof(data)) == sizeof(data) &&
        data[40] == 41 && data[42] == 0x6d && !memcmp(data + 48, inner, 56)) {
        VerifyOrQuit(!otMessageIsLoopbackToHostAllowed(&message));
        VerifyOrQuit(otMessageGetOrigin(&message) == OT_MESSAGE_ORIGIN_HOST_UNTRUSTED);
        matched++;
    }
    return false;
}

static void Check(const uint8_t *expected, unsigned count)
{
    inner = expected;
    matched = 0;
    auto *slot = instance->Get<ChildTable>().GetChildAtIndex(0);
    VerifyOrQuit(slot);
    instance->Get<MeshForwarder>().RemoveMessagesForChild(*slot, Inspect);
    VerifyOrQuit(matched == count);
}

int main()
{
    instance = testInitInstance();
    VerifyOrQuit(instance);
    otOperationalDataset dataset;
    SuccessOrQuit(otDatasetCreateNewNetwork(instance, &dataset));
    SuccessOrQuit(otDatasetSetActive(instance, &dataset));
    SuccessOrQuit(otIp6SetEnabled(instance, true));
    SuccessOrQuit(otThreadSetEnabled(instance, true));
    SuccessOrQuit(otThreadBecomeLeader(instance));
    group_cycle(instance, Register, Unregister, Check);
    testFreeInstance(instance);
    puts("PASS  simulated primary forwards registered UDP from lwIP into OpenThread MPL");
}
