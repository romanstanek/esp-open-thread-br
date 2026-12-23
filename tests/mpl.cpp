// Inspect OpenThread's forwarding queue before any radio tasklet runs.
// The test owns its input bytes but never accesses a sent message by its
// old handle. The mesh forwarder visits each queued message with a const
// predicate; returning false keeps the entire queue unchanged.
#include <cstring>
#include <openthread/dataset_ftd.h>
#include <openthread/thread_ftd.h>
#include "test_platform.h"
#include "test_util.h"
#include "instance/instance.hpp"

static ot::Instance *instance;
static uint8_t inner[1280];
static unsigned matching, tunnels;
static uint16_t length;

static bool Inspect(const ot::Message &message)
{
    uint8_t outer[48];
    static const uint8_t mpl[16] = {0xff, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xfc};
    if (message.GetType() != ot::Message::kTypeIp6 || message.GetLength() < sizeof(outer))
        return false;
    VerifyOrQuit(otMessageRead(&message, 0, outer, sizeof(outer)) == sizeof(outer));
    if (memcmp(outer + 24, mpl, 16) || outer[40] != 41)
        return false;
    tunnels++;
    uint8_t datagram[sizeof(inner)];
    VerifyOrQuit(otMessageGetOrigin(&message) == OT_MESSAGE_ORIGIN_HOST_UNTRUSTED);
    VerifyOrQuit(!otMessageIsLoopbackToHostAllowed(&message));
    VerifyOrQuit(outer[6] == 0 && outer[7] == 64);
    VerifyOrQuit(!memcmp(outer + 8, otThreadGetRloc(instance)->mFields.m8, 16));
    VerifyOrQuit(outer[41] == 0 && outer[42] == 0x6d && outer[43] == 2 && (outer[44] & 0xc0) == 0);
    VerifyOrQuit(((outer[4] << 8) | outer[5]) + 40 == message.GetLength());
    VerifyOrQuit(message.IsDirectTransmission());
    if (message.GetLength() != length + sizeof(outer))
        return false;
    VerifyOrQuit(otMessageRead(&message, sizeof(outer), datagram, length) == length);
    if (!memcmp(datagram, inner, length))
        matching++;
    return false;
}

static void Probe(uint16_t size, uint8_t hop, const char *source, uint16_t port, otError expected)
{
    length = size;
    memset(inner, 0, sizeof(inner));
    inner[0] = 0x60;
    inner[4] = inner[44] = (size - 40) >> 8;
    inner[5] = inner[45] = static_cast<uint8_t>(size - 40);
    inner[6] = 17;
    inner[7] = hop;
    otIp6Address src, dst;
    SuccessOrQuit(otIp6AddressFromString(source, &src));
    SuccessOrQuit(otIp6AddressFromString("ff35:40:fd12:3456:789a:bcde::1234", &dst));
    memcpy(inner + 8, src.mFields.m8, 16);
    memcpy(inner + 24, dst.mFields.m8, 16);
    inner[40] = 0xc0;
    inner[41] = 1;
    inner[42] = port >> 8;
    inner[43] = static_cast<uint8_t>(port);
    for (unsigned i = 48; i < size; i++) inner[i] = static_cast<uint8_t>(i);
    uint32_t checksum = size - 40 + 17;
    for (unsigned i = 8; i < size; i += 2) checksum += (inner[i] << 8) | inner[i + 1];
    while (checksum >> 16) checksum = (checksum >> 16) + (checksum & 0xffff);
    checksum = checksum == 0xffff ? 0xffff : ~checksum;
    inner[46] = static_cast<uint8_t>(checksum >> 8);
    inner[47] = static_cast<uint8_t>(checksum);

    // Match main/group_tx.c, including untrusted origin and loopback policy.
    otMessageSettings settings = {};
    settings.mLinkSecurityEnabled = true;
    settings.mPriority = OT_MESSAGE_PRIORITY_NORMAL;
    otMessage *packet = otIp6NewMessage(instance, &settings);
    VerifyOrQuit(packet);
    otMessageSetOrigin(packet, OT_MESSAGE_ORIGIN_HOST_UNTRUSTED);
    otMessageSetLoopbackToHostAllowed(packet, false);
    SuccessOrQuit(otMessageAppend(packet, inner, size));
    otError result = otIp6Send(instance, packet);
    unsigned before = tunnels;
    matching = tunnels = 0;
    ot::Child *slot = instance->Get<ot::ChildTable>().GetChildAtIndex(0);
    VerifyOrQuit(slot);
    instance->Get<ot::MeshForwarder>().RemoveMessagesForChild(*slot, Inspect);
    printf("inner=%u hop=%u port=%u result=%d matched=%u\n", size, hop, port, result, matching);
    VerifyOrQuit(result == expected);
    VerifyOrQuit(matching == (expected == OT_ERROR_NONE ? 1u : 0u));
    VerifyOrQuit(tunnels == before + matching);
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
    VerifyOrQuit(otThreadGetDeviceRole(instance) == OT_DEVICE_ROLE_LEADER);
    const char *external = "fdff:beef:1::2";
    Probe(64, 63, "fe80::a", 5540, OT_ERROR_DROP);
    Probe(64, 63, external, 5353, OT_ERROR_DROP);
    Probe(64, 63, external, 5540, OT_ERROR_NONE);
    Probe(64, 1, external, 5540, OT_ERROR_NONE);
    Probe(1280, 63, external, 5540, OT_ERROR_NONE);
    testFreeInstance(instance);
    puts("PASS  external ff35 UDP wrapped for MPL with unchanged inner datagram");
    return 0;
}
