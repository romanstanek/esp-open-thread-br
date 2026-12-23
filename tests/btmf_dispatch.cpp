// Test the firmware's UDP dispatch against the pinned OpenThread core.
// Only the platform calls are replaced. No local network sockets are opened.
#include <mutex>
#include <string>
#include <openthread/platform/udp.h>
#include "test_platform.h"
#include "test_util.h"
#include "instance/instance.hpp"

using namespace ot;

static std::string events;
static otUdpSocket *active;
static Ip6::Address group;
static char failAt;

static otError Record(otUdpSocket *socket, char event)
{
    VerifyOrQuit(socket && socket == active && socket->mNetifId == OT_NETIF_BACKBONE);
    events += event;
    return failAt == event ? OT_ERROR_FAILED : OT_ERROR_NONE;
}

extern "C" otError otPlatUdpSocket(otUdpSocket *socket)
{
    VerifyOrQuit(!active && !socket->mSockName.mPort);
    active = socket;
    return Record(socket, 'O');
}

extern "C" otError otPlatUdpBindToNetif(otUdpSocket *socket, otNetifIdentifier id)
{
    VerifyOrQuit(id == OT_NETIF_BACKBONE && !socket->mSockName.mPort);
    return Record(socket, 'I');
}

extern "C" otError otPlatUdpBind(otUdpSocket *socket)
{
    VerifyOrQuit(socket->mSockName.mPort == BackboneRouter::kBackboneUdpPort);
    VerifyOrQuit(otIp6IsAddressUnspecified(&socket->mSockName.mAddress));
    return Record(socket, 'B');
}

extern "C" otError otPlatUdpClose(otUdpSocket *socket)
{
    SuccessOrQuit(Record(socket, 'C'));
    active = nullptr;
    return OT_ERROR_NONE;
}

extern "C" otError otPlatUdpConnect(otUdpSocket *socket) { return Record(socket, 'X'); }

extern "C" otError otPlatUdpJoinMulticastGroup(otUdpSocket *socket, otNetifIdentifier id, const otIp6Address *address)
{
    VerifyOrQuit(id == OT_NETIF_BACKBONE && otIp6IsAddressEqual(address, &group));
    return Record(socket, 'J');
}

extern "C" otError otPlatUdpLeaveMulticastGroup(otUdpSocket *socket, otNetifIdentifier id, const otIp6Address *address)
{
    VerifyOrQuit(id == OT_NETIF_BACKBONE && otIp6IsAddressEqual(address, &group));
    return Record(socket, 'L');
}

extern "C" otError otPlatUdpSend(otUdpSocket *socket, otMessage *message, const otMessageInfo *info)
{
    VerifyOrQuit(info->mIsHostInterface && otIp6IsAddressEqual(&info->mPeerAddr, &group));
    VerifyOrQuit(info->mSockPort == BackboneRouter::kBackboneUdpPort);
    SuccessOrQuit(Record(socket, 'S'));
    otMessageFree(message);
    return OT_ERROR_NONE;
}

static void OrdinarySockets(Instance *instance)
{
    // DNS and SNTP open an unspecified socket directly. Public otUdpOpen
    // starts as ThreadHost and only picks the requested interface at bind.
    Ip6::Udp::Socket dns(*instance, nullptr, nullptr);
    SuccessOrQuit(dns.Open(Ip6::kNetifUnspecified));
    SuccessOrQuit(dns.Bind());
    SuccessOrQuit(dns.Close());
    for (auto id : {OT_NETIF_THREAD_INTERNAL, OT_NETIF_THREAD_HOST, OT_NETIF_UNSPECIFIED})
    {
        otUdpSocket socket{};
        otSockAddr addr{};
        otMessageInfo info{};
        SuccessOrQuit(otUdpOpen(instance, &socket, nullptr, nullptr));
        SuccessOrQuit(otUdpBind(instance, &socket, &addr, id));
        VerifyOrQuit(socket.mSockName.mPort != 0);
        SuccessOrQuit(otIp6AddressFromString("fd00::1", &info.mSockAddr));
        SuccessOrQuit(otIp6AddressFromString("fd00::2", &addr.mAddress));
        addr.mPort = 1234;
        SuccessOrQuit(otUdpConnect(instance, &socket, &addr));
        auto *message = otUdpNewMessage(instance, nullptr);
        VerifyOrQuit(message);
        SuccessOrQuit(otUdpSend(instance, &socket, message, &info));
        SuccessOrQuit(otUdpClose(instance, &socket));
    }
    VerifyOrQuit(events.empty());
}

int main()
{
    auto *instance = testInitInstance();
    VerifyOrQuit(instance);
    OrdinarySockets(instance);
    auto &local = instance->Get<BackboneRouter::Local>();
    auto &agent = instance->Get<BackboneRouter::BackboneTmfAgent>();
    local.SetEnabled(true);
    group = local.GetAllNetworkBackboneRoutersAddress();
    VerifyOrQuit(group.IsMulticast());

    // CoAP closes an opened socket on either bind failure.
    for (char fail : {'I', 'B'})
    {
        failAt = fail;
        VerifyOrQuit(agent.Start() == kErrorFailed);
        VerifyOrQuit(!active && events == (fail == 'I' ? "OIC" : "OIBC"));
        events.clear();
    }

    // The agent logs join errors but still reports successful startup. A
    // repeated Start joins again on the same already-bound socket.
    failAt = 'J';
    SuccessOrQuit(agent.Start());
    VerifyOrQuit(events == "OIBJ");
    failAt = 0;
    SuccessOrQuit(agent.Start());
    VerifyOrQuit(events == "OIBJJ");
    agent.UnsubscribeMulticast(group);
    agent.SubscribeMulticast(group);
    otMessageInfo info{};
    info.mPeerAddr = group;
    info.mPeerPort = BackboneRouter::kBackboneUdpPort;
    info.mIsHostInterface = true;
    auto *message = otUdpNewMessage(instance, nullptr);
    VerifyOrQuit(message);
    SuccessOrQuit(otUdpSend(instance, active, message, &info));
    SuccessOrQuit(agent.Stop());
    SuccessOrQuit(agent.Stop());
    VerifyOrQuit(!active && events == "OIBJJLJSC");
    events.clear();
    SuccessOrQuit(agent.Start());
    SuccessOrQuit(agent.Stop());
    VerifyOrQuit(!active && events == "OIBJC");
    local.SetEnabled(false);
    testFreeInstance(instance);
    puts("PASS  Backbone TMF uses platform UDP while ordinary sockets stay internal");
}
