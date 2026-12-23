// Two independent OpenThread stacks. The router runs a Thread DNS client
// and the native proxy. A second process publishes on the simulated LAN.
#include <errno.h>
#include <initializer_list>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#define main upstream_srp_main
#include "test_srp_server.cpp"
#undef main
#include <openthread/border_routing.h>
#include <openthread/dns_client.h>
#include <openthread/dnssd_server.h>
#include <openthread/mdns.h>
extern "C" {
#include "srp.h"
#include "srp_mdns.h"
}

using namespace ot;
static constexpr uint32_t kLan = 7;
// The upstream unit platform rejects every solicitation. A simulated
// Ethernet link accepts ND output, with no competing routers present.
extern "C" otError otPlatInfraIfSendIcmp6Nd(otInstance *, uint32_t index, const otIp6Address *,
                                           const uint8_t *, uint16_t)
{
    VerifyOrQuit(index == kLan);
    return OT_ERROR_NONE;
}
#include "native_browse.hpp"
#include "native_publisher.hpp"

static bool publisher, listening, isolated;
static int channel;
static uint8_t local[16] = {0xfe, 0x80}, remote[16] = {0xfe, 0x80};
static unsigned sentQueries, receivedAnswers;

// Batch outbound datagrams so receive callbacks cannot re-enter the sender.
struct Datagram {
    uint16_t length;
    uint8_t unicast;
    uint8_t data[LAB_MDNS_MAX_MESSAGE];
};
static Datagram queued[32];
static unsigned count;

static bool Open(uint32_t index)
{
    VerifyOrQuit(index == kLan && !listening);
    listening = true;
    return true;
}

static void Close(void)
{
    listening = false;
    count = 0;
}

static bool Send(const uint8_t *dst, uint16_t port, uint32_t index, const uint8_t *data, uint16_t size)
{
    static const uint8_t group[16] = {0xff, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xfb};
    VerifyOrQuit(listening && index == kLan && port == LAB_MDNS_PORT);
    VerifyOrQuit(size >= LAB_MDNS_MIN_MESSAGE && size <= LAB_MDNS_MAX_MESSAGE && count < 32);
    Datagram &packet = queued[count++];
    packet.unicast = memcmp(dst, group, 16) != 0;
    VerifyOrQuit(!packet.unicast || !memcmp(dst, remote, 16));
    packet.length = size;
    memcpy(packet.data, data, size);
    if (!(data[2] & 0x80)) sentQueries++;
    return true;
}

static void Transfer(void *data, size_t len, bool sending)
{
    uint8_t *p = static_cast<uint8_t *>(data);
    while (len) {
        ssize_t n = sending ? write(channel, p, len) : read(channel, p, len);
        if (n < 0 && errno == EINTR) continue;
        VerifyOrQuit(n > 0);
        p += n;
        len -= n;
    }
}

static void Flush(void)
{
    unsigned batch = count;
    Transfer(&batch, sizeof(batch), true);
    for (unsigned i = 0; i < batch; ++i) {
        Datagram &packet = queued[i];
        Transfer(&packet, offsetof(Datagram, data) + packet.length, true);
        if (!packet.unicast)
            lab_srp_mdns_rx(sInstance, kLan, local, LAB_MDNS_PORT, false, packet.data, packet.length);
    }
    // Responses queued during loopback belong to the next tick.
    count -= batch;
    memmove(queued, queued + batch, count * sizeof(Datagram));
}

static void Receive(void)
{
    unsigned batch;
    Transfer(&batch, sizeof(batch), false);
    VerifyOrQuit(batch <= 32);
    for (unsigned i = 0; i < batch; ++i) {
        Datagram packet;
        Transfer(&packet, offsetof(Datagram, data), false);
        VerifyOrQuit(packet.length >= LAB_MDNS_MIN_MESSAGE && packet.length <= LAB_MDNS_MAX_MESSAGE);
        Transfer(packet.data, packet.length, false);
        if (!listening || isolated) continue;
        if (packet.data[2] & 0x80) receivedAnswers++;
        lab_srp_mdns_rx(sInstance, kLan, remote, LAB_MDNS_PORT, packet.unicast, packet.data, packet.length);
    }
}

static void Tick(unsigned ms)
{
    VerifyOrQuit(ms % 100 == 0);
    for (; ms; ms -= 100) {
        AdvanceTime(100);
        if (publisher) {
            Receive();
            Flush();
        } else {
            Flush();
            Receive();
        }
    }
    VerifyOrQuit(otBorderRoutingGetState(sInstance) == OT_BORDER_ROUTING_STATE_RUNNING);
}

static void Start(void)
{
    VerifyOrQuit(lab_srp_mdns_start(sInstance) && listening);
    lab_srp_mdns_addresses(sInstance, kLan, &local, 1);
}

static constexpr unsigned kTtl = 120;

static void Browse(const char *instance = nullptr, const char *host = nullptr, uint16_t port = 0,
                   const char *address = nullptr, const char *txt = nullptr)
{
    if (!publisher) BeginBrowse();
    Tick(8000);
    if (!publisher) CheckBrowse(instance, host, port, address, txt, kTtl);
}

enum class Pending { Update, Goodbye, Stop, Expire, Unchanged };

static void CheckPartial(const NativeBrowseResult &result)
{
    VerifyOrQuit(result.callbacks == 1 && result.error == kErrorNone &&
                 !strcmp(result.label, "office") && result.info.mPort == 631 &&
                 result.info.mTtl && !result.info.mHostAddressTtl);
}

static void PendingBrowse(Pending action, const char *address)
{
    // Let PTR, SRV and TXT arrive without AAAA. The proxy has already
    // appended those records by the time we change the publication.
    if (!publisher) lab_srp_mdns_stop(sInstance);
    if (publisher) Publish("office", "desk", 631, nullptr, "id=1", action == Pending::Expire ? 3 : kTtl);
    Tick(10000);
    unsigned before = receivedAnswers;
    // Fill every slot. The native proxy can share one resolver across
    // the pending requests. Each must still get exactly one callback.
    NativeBrowseResult pending[4]{};
    if (publisher) CheckPublished();
    else {
        Start();
        for (auto &result : pending) BeginBrowse(result);
    }
    Tick(1500);
    if (!publisher) {
        VerifyOrQuit(receivedAnswers > before && otDnssdGetNextQuery(sInstance, nullptr));
        for (auto &result : pending) VerifyOrQuit(!result.callbacks);
    }
    if (action == Pending::Update) {
        if (publisher) Publish("office", "desk", 9631, address, "id=3", kTtl);
    } else if (action == Pending::Goodbye) {
        if (publisher) Withdraw();
    } else if (action == Pending::Stop) {
        if (!publisher) lab_srp_mdns_stop(sInstance);
    } else if (action == Pending::Expire) {
        isolated = true;
    }
    Tick(6500);
    if (!publisher) {
        VerifyOrQuit(!otDnssdGetNextQuery(sInstance, nullptr));
        for (const auto &result : pending) {
#ifdef OPENBR_SPLIT
            if (action == Pending::Update) CheckBrowse("office", "desk", 9631, address, "id=3", 10, result);
            else if (action == Pending::Unchanged) CheckPartial(result);
            else CheckBrowse(nullptr, nullptr, 0, nullptr, nullptr, 0, result);
#else
            // Stock combines old SRV and TXT with the new address, or
            // returns withdrawn records on cancellation or timeout.
            if (action == Pending::Update) CheckBrowse("office", "desk", 631, address, "id=1", 10, result);
            else CheckPartial(result);
#endif
        }
    }
    if (action == Pending::Update) Browse("office", "desk", 9631, address, "id=3");
    else if (action != Pending::Unchanged) Browse();
    isolated = false;
    if (publisher && action != Pending::Goodbye) Withdraw();
    Tick(5000);
}

int main(void)
{
    int ends[2];
    VerifyOrQuit(socketpair(AF_UNIX, SOCK_STREAM, 0, ends) == 0);
    pid_t child = fork();
    VerifyOrQuit(child >= 0);
    alarm(45);
    publisher = child == 0;
    close(ends[!publisher]);
    channel = ends[publisher];
    local[15] = publisher ? 2 : 1;
    remote[15] = publisher ? 1 : 2;
    InitTest();
#if OPENTHREAD_CONFIG_BORDER_AGENT_ENABLE
    sInstance->Get<MeshCoP::BorderAgent::Manager>().SetEnabled(false);
#endif
    SuccessOrQuit(otBorderRoutingInit(sInstance, kLan, true));
    SuccessOrQuit(otBorderRoutingSetEnabled(sInstance, true));
    Tick(30000);
    VerifyOrQuit(lab_srp_start(sInstance));
    Tick(10000);
    VerifyOrQuit(otSrpServerGetState(sInstance) == OT_SRP_SERVER_STATE_RUNNING);
    auto &client = sInstance->Get<Srp::Client>();
    if (!publisher) client.EnableAutoStartMode(nullptr, nullptr);
    Tick(5000);
    VerifyOrQuit(publisher || client.IsRunning());
    static const lab_mdns_backend backend = {Open, Close, Send};
    VerifyOrQuit(lab_srp_mdns_bind(&backend, kLan));

    // Use the router's actual favored Ethernet /64 for both service hosts.
    otIp6Prefix prefix;
    SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(sInstance, &prefix));
    VerifyOrQuit(prefix.mLength == 64);
    otIp6Address addr = {};
    Transfer(prefix.mPrefix.mFields.m8, 8, !publisher);
    memcpy(addr.mFields.m8, prefix.mPrefix.mFields.m8, 8);
    char first[OT_IP6_ADDRESS_STRING_SIZE], second[OT_IP6_ADDRESS_STRING_SIZE];
    addr.mFields.m8[15] = 42;
    otIp6AddressToString(&addr, first, sizeof(first));
    addr.mFields.m8[15] = 43;
    otIp6AddressToString(&addr, second, sizeof(second));
    if (publisher) {
        Start();
        Publish("office", "desk", 631, first, "id=1", kTtl);
    }
    Tick(10000);
    if (publisher) CheckPublished();
    Browse();
    if (!publisher) {
        VerifyOrQuit(!sentQueries && !receivedAnswers);
        Start();
    }
    Browse("office", "desk", 631, first, "id=1");
    if (!publisher) VerifyOrQuit(sentQueries && receivedAnswers);

    if (publisher) Withdraw();
    Tick(5000);
    Browse();
    if (publisher) Publish("studio", "bench", 8631, second, "id=2", kTtl);
    Tick(10000);
    if (publisher) CheckPublished();
    Browse("studio", "bench", 8631, second, "id=2");

    // Keep the instance and host names while replacing SRV, TXT and AAAA.
    if (publisher) Publish("studio", "bench", 9631, first, "id=3", kTtl);
    Tick(10000);
    if (publisher) CheckPublished();
    Browse("studio", "bench", 9631, first, "id=3");

    // Silence without goodbye. Allow the last cached response to expire.
    isolated = true;
    Tick((kTtl + 5) * 1000);
    Browse();
    isolated = false;
    Browse("studio", "bench", 9631, first, "id=3");
    if (!publisher) lab_srp_mdns_stop(sInstance);
    unsigned before = sentQueries;
    Browse();
    if (!publisher) {
        VerifyOrQuit(!listening && sentQueries == before);
        Start();
    }
    Browse("studio", "bench", 9631, first, "id=3");
    if (publisher) Withdraw();
    Tick(5000);
    Browse();
    for (Pending action : {Pending::Update, Pending::Unchanged, Pending::Goodbye, Pending::Expire, Pending::Stop})
        PendingBrowse(action, second);
    lab_mdns_stats stats = lab_srp_mdns_stats();
    VerifyOrQuit(!stats.tx_dropped && !stats.rx_dropped && !stats.open_failed);
    lab_srp_stop(sInstance);
    FinalizeTest();
    close(channel);
    if (publisher) _exit(0);
    int status;
    VerifyOrQuit(waitpid(child, &status, 0) == child && WIFEXITED(status) && !WEXITSTATUS(status));
#ifdef OPENBR_SPLIT
    puts("PASS  pending LAN browse rechecks updates, goodbye, expiry and shutdown");
#else
    puts("PASS  stock pending LAN browse reproduces mixed and withdrawn answers");
#endif
    puts("PASS  native Thread browse resolves Ethernet rename, withdrawal, silent expiry and restart");
    return 0;
}
