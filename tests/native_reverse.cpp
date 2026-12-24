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

static bool publisher, listening, isolated, tracing;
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
    VerifyOrQuit(!tracing);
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

static void Trace(const Datagram &packet, const char *sender)
{
    if (!tracing || publisher) return;
    printf("REVERSE %u %s %u ", unsigned(otPlatAlarmMilliGetNow()), sender, unsigned(packet.unicast));
    for (unsigned j = 0; j < packet.length; ++j) printf("%02x", packet.data[j]);
    putchar('\n');
}

static void Flush(void)
{
    unsigned batch = count;
    Transfer(&batch, sizeof(batch), true);
    for (unsigned i = 0; i < batch; ++i) {
        Datagram &packet = queued[i];
        Transfer(&packet, offsetof(Datagram, data) + packet.length, true);
        Trace(packet, "proxy");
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
        if (isolated) continue;
        Trace(packet, "publisher");
        if (!listening) continue;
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

enum class Pending { Update, TxtOnly, Goodbye, Stop, Expire, Unchanged };

static void CheckPartial(const NativeBrowseResult &result)
{
    VerifyOrQuit(result.callbacks == 1 && result.error == kErrorNone &&
                 !strcmp(result.label, "office") && result.info.mPort == 631 &&
                 result.info.mTtl && !result.info.mHostAddressTtl);
}

static void UpdatePendingTxt(const char *address, const NativeBrowseResult (&pending)[4])
{
    // Subscribe after the browse has cached the initial TXT. Deliver
    // only a TXT replacement while all four requests wait for AAAA.
    static unsigned version;
    version = 0;
    otMdnsTxtResolver resolver{};
    if (publisher) Publish("office", "desk", 631, nullptr, "id=4", kTtl);
    else {
        resolver.mServiceInstance = "office";
        resolver.mServiceType = "_printer._tcp";
        resolver.mInfraIfIndex = kLan;
        resolver.mCallback = [](otInstance *ot, const otMdnsTxtResult *result) {
            VerifyOrQuit(ot == sInstance && result->mInfraIfIndex == kLan && result->mTtl);
            VerifyOrQuit(!strcmp(result->mServiceInstance, "office") &&
                         !strcmp(result->mServiceType, "_printer._tcp"));
            VerifyOrQuit(result->mTxtDataLength == 5 && !memcmp(result->mTxtData, "\004id=", 4));
            unsigned next = result->mTxtData[4] - '0';
            VerifyOrQuit((!version && next == 1) || (version == 1 && next == 4));
            version = next;
        };
        SuccessOrQuit(otMdnsStartTxtResolver(sInstance, &resolver));
        VerifyOrQuit(version == 1);
    }
    // The two stacks run in different processes. Let the router signal
    // the first tick with the new value before the publisher adds AAAA.
    bool observed = false;
    for (unsigned tick = 0; tick < 10 && !observed; ++tick) {
        Tick(100);
        if (!publisher) {
            VerifyOrQuit(otDnssdGetNextQuery(sInstance, nullptr));
            for (const auto &result : pending) VerifyOrQuit(!result.callbacks);
            observed = version == 4;
        }
        Transfer(&observed, sizeof(observed), !publisher);
    }
    VerifyOrQuit(observed);
    if (!publisher) {
        SuccessOrQuit(otMdnsStopTxtResolver(sInstance, &resolver));
    } else {
        CheckPublished();
        SuccessOrQuit(otIp6AddressFromString(address, &printer.address));
        printer.host.mAddressesLength = 1;
        SuccessOrQuit(otMdnsRegisterHost(sInstance, &printer.host, printer.hostId, PrinterRegistered));
    }
}

static void ReadServiceInfo(const otDnsServiceResponse *answer, NativeBrowseResult &r)
{
    auto &info = r.info;
    info.mHostNameBuffer = r.host;
    info.mHostNameBufferSize = sizeof(r.host);
    info.mTxtData = r.txt;
    info.mTxtDataSize = sizeof(r.txt);
    r.error = otDnsServiceResponseGetServiceInfo(answer, &info);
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
    if (action == Pending::TxtOnly) {
        UpdatePendingTxt(address, pending);
    } else if (action == Pending::Update) {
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
            else if (action == Pending::TxtOnly) CheckBrowse("office", "desk", 631, address, "id=4", 10, result);
            else if (action == Pending::Unchanged) CheckPartial(result);
            else CheckBrowse(nullptr, nullptr, 0, nullptr, nullptr, 0, result);
#else
            // Stock combines old SRV and TXT with the new address, or
            // returns withdrawn records on cancellation or timeout.
            if (action == Pending::Update || action == Pending::TxtOnly)
                CheckBrowse("office", "desk", 631, address, "id=1", 10, result);
            else CheckPartial(result);
#endif
        }
    }
    if (action == Pending::Update) Browse("office", "desk", 9631, address, "id=3");
    else if (action == Pending::TxtOnly) Browse("office", "desk", 631, address, "id=4");
    else if (action != Pending::Unchanged) Browse();
    else {
        // Direct printer resolution must still return metadata without
        // an address. Only operational Matter lookups require a retry.
        NativeBrowseResult direct{};
        if (!publisher) {
            auto callback = [](otError error, const otDnsServiceResponse *answer, void *ctx) {
                auto &r = *static_cast<NativeBrowseResult *>(ctx);
                SuccessOrQuit(error);
                ++r.callbacks;
                char name[128];
                SuccessOrQuit(otDnsServiceResponseGetServiceName(answer, r.label, sizeof(r.label), name, sizeof(name)));
                VerifyOrQuit(StringMatch(name, kPrinterService));
                ReadServiceInfo(answer, r);
            };
            otDnsQueryConfig config{};
            config.mServiceMode = OT_DNS_SERVICE_MODE_SRV_TXT;
            config.mResponseTimeout = 15000;
            config.mMaxTxAttempts = 1;
            SuccessOrQuit(otDnsClientResolveService(sInstance, "office", kPrinterService, callback, &direct, &config));
        }
        Tick(8000);
        if (!publisher) {
            CheckPartial(direct);
            VerifyOrQuit(!strcmp(direct.host, "desk.default.service.arpa.") &&
                         direct.info.mTxtDataSize == 5 && !memcmp(direct.txt, "\004id=1", 5));
        }
    }
    isolated = false;
    if (publisher && action != Pending::Goodbye) Withdraw();
    Tick(5000);
}

static constexpr char kMatter[] = "_matter._tcp.default.service.arpa.";
static constexpr char kNode[] = "0123456789ABCDEF-0000000000000001";

#ifdef OPENBR_SPLIT
#include "native_fallback.hpp"
#endif

template <bool stockFollowup = false>
static void ResolveMatter(NativeBrowseResult &result, otDnsServiceMode mode = OT_DNS_SERVICE_MODE_SRV_TXT)
{
    auto callback = [](otError error, const otDnsServiceResponse *answer, void *ctx) {
        auto &r = *static_cast<NativeBrowseResult *>(ctx);
        VerifyOrQuit(++r.callbacks == 1);
        r.error = error;
        if (error != kErrorNone) return;
        char service[128];
        SuccessOrQuit(otDnsServiceResponseGetServiceName(answer, r.label, sizeof(r.label), service, sizeof(service)));
        // The pinned client exposes the follow-up AAAA question as
        // the response name after a separate host lookup.
        if (stockFollowup) {
            VerifyOrQuit(StringMatch(r.label, "desk") && StringMatch(service, "default.service.arpa."));
        } else {
            VerifyOrQuit(StringMatch(r.label, kNode) && StringMatch(service, kMatter));
        }
        ReadServiceInfo(answer, r);
    };
    otDnsQueryConfig config{};
    config.mResponseTimeout = 15000;
    config.mMaxTxAttempts = 1;
    config.mNat64Mode = OT_DNS_NAT64_DISALLOW;
    config.mServiceMode = mode;
    if (mode == OT_DNS_SERVICE_MODE_TXT)
        SuccessOrQuit(otDnsClientResolveService(sInstance, kNode, kMatter, callback, &result, &config));
    else
        SuccessOrQuit(otDnsClientResolveServiceAndHostAddress(sInstance, kNode, kMatter, callback, &result, &config));
}

static void CheckMatter(const NativeBrowseResult &result, const char *address, uint16_t port, bool srvOnly = false)
{
    VerifyOrQuit(result.callbacks == 1);
    const auto &info = result.info;
    if (!port) {
        VerifyOrQuit(result.error == kErrorNotFound && !info.mPort && !info.mTtl && !info.mHostAddressTtl);
        return;
    }
    SuccessOrQuit(result.error);
    VerifyOrQuit(info.mPort == port && !strcmp(result.host, "desk.default.service.arpa."));
    Ip6::Address expected;
    SuccessOrQuit(expected.FromString(address));
    VerifyOrQuit(AsCoreType(&info.mHostAddress) == expected);
    VerifyOrQuit(info.mTtl && info.mTtl <= 10 && info.mHostAddressTtl && info.mHostAddressTtl <= 10);
    if (srvOnly) {
        VerifyOrQuit(!info.mTxtDataTtl && !info.mTxtDataSize);
    } else {
        VerifyOrQuit(info.mTxtDataTtl && info.mTxtDataTtl <= 10 && !info.mTxtDataTruncated &&
                     info.mTxtDataSize == 4 && !memcmp(result.txt, port == 5540 ? "\003T=1" : "\003T=2", 4));
    }
}

static void BrowseController(const char *address)
{
    static constexpr char fabric[] = "_I0123456789ABCDEF._sub._matter._tcp.default.service.arpa.";
    static constexpr char other[] = "_I0123456789ABCDE0._sub._matter._tcp.default.service.arpa.";
    NativeBrowseResult match{}, wrong{};
    const unsigned queries = sentQueries, answers = receivedAnswers;
    if (!publisher) BeginBrowse(match, fabric);
    Tick(8000);
    if (!publisher) {
        VerifyOrQuit(!otDnssdGetNextQuery(sInstance, nullptr));
        if (!address) {
            CheckBrowse(nullptr, nullptr, 0, nullptr, nullptr, 0, match);
        } else {
            VerifyOrQuit(sentQueries > queries && receivedAnswers > answers);
            CheckBrowse(kNode, "02112233445A", 5550, address, "", 10, match);
            // The correct service is now cached. A browse for a different
            // fabric must not fall back to the base operational service.
            BeginBrowse(wrong, other);
        }
    }
    if (!address) return;
    Tick(8000);
    if (!publisher) {
        CheckBrowse(nullptr, nullptr, 0, nullptr, nullptr, 0, wrong);
        VerifyOrQuit(!otDnssdGetNextQuery(sInstance, nullptr));
    }
}

static void BenchController(const char *address)
{
    // Match tools/matter_publisher.c. Resolve the operational instance
    // directly before any subtype browse can populate the proxy cache.
    static constexpr char subtype[] = "_I0123456789ABCDEF";
    static bool seen;
    if (publisher) Publish(kNode, "02112233445A", 5550, address, "", kTtl, "_matter._tcp", subtype);
    else lab_srp_mdns_stop(sInstance);
    Tick(10000);
    const unsigned queries = sentQueries, answers = receivedAnswers;
    NativeBrowseResult cold{}, withdrawn{};
    if (publisher) CheckPublished();
    else {
        Start();
        ResolveMatter(cold);
    }
    Tick(8000);
    otMdnsBrowser browser{};
    if (!publisher) {
        VerifyOrQuit(sentQueries > queries && receivedAnswers > answers && !otDnssdGetNextQuery(sInstance, nullptr));
        CheckBrowse(kNode, "02112233445A", 5550, address, "", 10, cold);
        // Clear the direct resolution before the Thread DNS subtype browse.
        lab_srp_mdns_stop(sInstance);
        Start();
    }
    BrowseController(address);
    if (!publisher) {
        browser.mServiceType = "_matter._tcp";
        browser.mSubTypeLabel = subtype;
        browser.mInfraIfIndex = kLan;
        browser.mCallback = [](otInstance *ot, const otMdnsBrowseResult *result) {
            VerifyOrQuit(ot == sInstance && result->mInfraIfIndex == kLan && result->mTtl &&
                         result->mSubTypeLabel && !strcmp(result->mSubTypeLabel, subtype) &&
                         !strcmp(result->mServiceType, "_matter._tcp") && !strcmp(result->mServiceInstance, kNode));
            seen = true;
        };
        SuccessOrQuit(otMdnsStartBrowser(sInstance, &browser));
    }
    Tick(3000);
    const unsigned prior = receivedAnswers;
    if (publisher) Withdraw();
    else {
        VerifyOrQuit(seen);
        SuccessOrQuit(otMdnsStopBrowser(sInstance, &browser));
    }
    Tick(5000);
    if (!publisher) {
        VerifyOrQuit(receivedAnswers > prior);
        ResolveMatter(withdrawn);
    }
    Tick(8000);
    if (!publisher) {
        CheckMatter(withdrawn, address, 0);
        VerifyOrQuit(!otDnssdGetNextQuery(sInstance, nullptr));
    }
    BrowseController(nullptr);
}

static void PendingMatter(bool goodbye, const char *address)
{
    // Start cold, without a PTR browse. The host's address is learned
    // after the operational service has changed or been withdrawn.
    if (!publisher) lab_srp_mdns_stop(sInstance);
    if (publisher) Publish(kNode, "desk", 5540, nullptr, "T=1", kTtl, "_matter._tcp");
    Tick(10000);
    unsigned before = receivedAnswers;
    NativeBrowseResult pending[4]{};
    if (publisher) CheckPublished();
    else {
        Start();
        for (auto &result : pending)
            ResolveMatter(result, &result == &pending[3] ? OT_DNS_SERVICE_MODE_SRV : OT_DNS_SERVICE_MODE_SRV_TXT);
    }
    Tick(1000);
#ifdef OPENBR_SPLIT
    NativeBrowseResult busy{};
    if (!publisher) ResolveMatter(busy);
#endif
    Tick(500);
    if (!publisher) {
#ifdef OPENBR_SPLIT
        VerifyOrQuit(busy.callbacks == 1 && busy.error == kErrorFailed);
#endif
        VerifyOrQuit(receivedAnswers > before && otDnssdGetNextQuery(sInstance, nullptr));
        for (auto &result : pending) VerifyOrQuit(!result.callbacks);
    }
    if (goodbye) {
        if (publisher) Withdraw();
        Tick(2000);
    }
    if (publisher) Publish(goodbye ? "0123456789ABCDEF-0000000000000002" : kNode,
                           "desk", 5541, address, "T=2", kTtl, "_matter._tcp");
    Tick(8000);
    if (publisher) CheckPublished();
    else {
        VerifyOrQuit(!otDnssdGetNextQuery(sInstance, nullptr));
        for (const auto &result : pending) {
#ifdef OPENBR_SPLIT
            CheckMatter(result, address, goodbye ? 0 : 5541, &result == &pending[3]);
#else
            CheckMatter(result, address, 5540, &result == &pending[3]);
#endif
        }
    }
    // Reuse the slots after completion. Even the original responder
    // must see an updated tuple or an absent service on a fresh lookup.
    NativeBrowseResult fresh{};
    if (!publisher) ResolveMatter(fresh);
    Tick(8000);
    if (!publisher) CheckMatter(fresh, address, goodbye ? 0 : 5541);
    if (publisher) Withdraw();
    Tick(5000);
}

static void Retarget(unsigned delay, const char *first, const char *second, otDnsServiceMode mode,
                     bool changed = false)
{
    const char *expected = changed ? "T=2" : "T=1";
    if (!publisher) lab_srp_mdns_stop(sInstance);
    else Publish(kNode, "desk", 5540, nullptr, "T=1", kTtl, "_matter._tcp");
    Tick(10000);
    NativeBrowseResult pending{}, fresh{};
    if (publisher) CheckPublished();
    else {
        Start();
#ifdef OPENBR_SPLIT
        if (mode == OT_DNS_SERVICE_MODE_SRV_TXT_OPTIMIZE) StartFallback();
        ResolveMatter(pending, mode);
#else
        if (delay > 6000) ResolveMatter<true>(pending, mode);
        else ResolveMatter(pending, mode);
#endif
    }
    Tick(delay);
    otMdnsHost oldHost{};
    otIp6Address oldAddr{};
    if (!publisher) {
#ifdef OPENBR_SPLIT
        if (mode == OT_DNS_SERVICE_MODE_SRV_TXT_OPTIMIZE) CheckFallback();
#endif
        auto *q = otDnssdGetNextQuery(sInstance, nullptr);
        char name[OT_DNS_MAX_NAME_SIZE]{};
        if (delay < 6000 || mode == OT_DNS_SERVICE_MODE_SRV_TXT_OPTIMIZE) {
            VerifyOrQuit(q && !pending.callbacks &&
                         otDnssdGetQueryTypeAndName(q, &name) == OT_DNSSD_QUERY_TYPE_RESOLVE);
        } else {
#ifdef OPENBR_SPLIT
            VerifyOrQuit(!q && pending.callbacks == 1 && pending.error == kErrorFailed);
#else
            VerifyOrQuit(q && !pending.callbacks &&
                         otDnssdGetQueryTypeAndName(q, &name) == OT_DNSSD_QUERY_TYPE_RESOLVE_HOST &&
                         StringMatch(name, "desk.default.service.arpa."));
#endif
        }
    } else {
        // Move the target in place, optionally changing TXT in the same update.
        printer.serviceReady = false;
        printer.hostId += 2;
        if (changed) printer.txt[3] = '2';
        printer.service.mHostName = "bench";
        printer.host.mHostName = "bench";
        printer.host.mAddressesLength = 1;
        SuccessOrQuit(otIp6AddressFromString(second, &printer.address));
        SuccessOrQuit(otMdnsRegisterHost(sInstance, &printer.host, printer.hostId, PrinterRegistered));
        SuccessOrQuit(otMdnsRegisterService(sInstance, &printer.service, printer.hostId + 1, PrinterRegistered));
    }
    Tick(1800);
    // In the paired cases leave the cache untouched by any other query.
    if (!publisher && !changed) ResolveMatter(fresh);
    // The SRV-only case needs time for a fresh TXT query. In the
    // early case release desk before the original six-second timeout.
    Tick(delay < 6000 ? 300 : 2000);
    if (!publisher && !changed) CheckBrowse(kNode, "bench", 5540, second, expected, 10, fresh);
    if (publisher) {
        CheckPublished();
        oldHost.mHostName = "desk";
        oldHost.mAddresses = &oldAddr;
        oldHost.mAddressesLength = 1;
        oldHost.mTtl = kTtl;
        SuccessOrQuit(otIp6AddressFromString(first, &oldAddr));
        SuccessOrQuit(otMdnsRegisterHost(sInstance, &oldHost, 6000, nullptr));
    }
    Tick(9000);
    if (!publisher) {
#ifdef OPENBR_SPLIT
        if (delay < 6000 || mode == OT_DNS_SERVICE_MODE_SRV_TXT_OPTIMIZE)
            CheckBrowse(kNode, "bench", 5540, second, expected, 10, pending);
        else VerifyOrQuit(pending.callbacks == 1 && pending.error == kErrorFailed && !pending.info.mPort);
#else
        CheckMatter(pending, first, 5540, mode == OT_DNS_SERVICE_MODE_SRV);
#endif
        VerifyOrQuit(!otDnssdGetNextQuery(sInstance, nullptr));
    } else {
        SuccessOrQuit(otMdnsUnregisterHost(sInstance, &oldHost));
        Withdraw();
    }
    Tick(5000);
}

#ifdef OPENBR_SPLIT
#include "native_paired.hpp"
#endif

#include "native_lifecycle.hpp"

static void CachedBrowseTtl(const char *address)
{
    // Start with an empty proxy cache after the initial announcements.
    if (publisher) Publish("office", "desk", 631, address, "id=1", 12);
    else lab_srp_mdns_stop(sInstance);
    Tick(10000);
    if (publisher) CheckPublished();
    else {
        Start();
        BeginBrowse();
    }
    Tick(1500);
    if (!publisher) CheckBrowse("office", "desk", 631, address, "id=1", 10);

    // All records arrived in the first 1.5 s of this query. At 11.5 s
    // they have 0.5–2 s left and no refresh can reach the proxy.
    isolated = true;
    unsigned answers = receivedAnswers;
    Tick(10000);
    Browse("office", "desk", 631, address, "id=1");
    if (!publisher) {
        VerifyOrQuit(receivedAnswers == answers);
        const auto &info = sNativeBrowse.info;
        for (uint32_t ttl : {info.mTtl, info.mTxtDataTtl, info.mHostAddressTtl}) {
#ifdef OPENBR_SPLIT
            VerifyOrQuit(ttl >= 1 && ttl <= 2);
#else
            VerifyOrQuit(ttl == 10);
#endif
        }
    }
    Browse(); // The repeated query must not extend the proxy cache lifetime.
    isolated = false;
    if (publisher) Withdraw();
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
    // Only the router emits the wire trace. Child diagnostics on stderr
    // remain visible without interleaving unit-platform logs with frames.
    if (publisher) VerifyOrQuit(freopen("/dev/null", "w", stdout));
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
    static const lab_mdns_backend backend = {Open, Close, Send, nullptr};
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
    for (Pending action : {Pending::Update, Pending::TxtOnly, Pending::Unchanged,
                           Pending::Goodbye, Pending::Expire, Pending::Stop})
        PendingBrowse(action, second);
    PendingMatter(false, second);
    PendingMatter(true, second);
    BenchController(first);
    Retarget(1500, first, second, OT_DNS_SERVICE_MODE_SRV_TXT);
    Retarget(6500, first, second, OT_DNS_SERVICE_MODE_SRV_TXT);
    Retarget(6500, first, second, OT_DNS_SERVICE_MODE_SRV);
#ifdef OPENBR_SPLIT
    Retarget(6500, first, second, OT_DNS_SERVICE_MODE_SRV_TXT_OPTIMIZE, true);
    Retarget(1500, first, second, OT_DNS_SERVICE_MODE_SRV_TXT_SEPARATE, true);
    PairedShutdown(second);
    UnpairedMatter();
#endif
    ReverseLifecycle(first);
    ReverseLifecycle(first, true);
    CachedBrowseTtl(first);
    lab_mdns_stats stats = lab_srp_mdns_stats();
    VerifyOrQuit(!stats.tx_dropped && !stats.rx_dropped && !stats.open_failed);
    lab_srp_stop(sInstance);
    FinalizeTest();
    close(channel);
    if (publisher) _exit(0);
    int status;
    VerifyOrQuit(waitpid(child, &status, 0) == child && WIFEXITED(status) && !WEXITSTATUS(status));
    puts("PASS  cold direct controller lookup verifies port 5550, empty TXT, fabric subtype and withdrawal");
    puts("PASS  Thread DNS browse finds only the matching Matter fabric and clears on withdrawal");
#ifdef OPENBR_SPLIT
    puts("PASS  paired Matter fallback rechecked changed TXT and target, shutdown and ambiguous lookups");
    puts("PASS  moved Matter service resolved before deadline and partial SRV and SRV/TXT required fresh lookups");
    puts("PASS  four pending browses returned updated TXT at unchanged port 631 after delayed AAAA");
    puts("PASS  pending LAN browse rechecks updates, goodbye, expiry and shutdown");
    puts("PASS  cold direct Matter resolution rechecks updates and withdrawal before returning an address");
#else
    puts("PASS  stock Matter lookups returned the old host after the service moved");
    puts("PASS  four stock pending browses returned stale TXT at unchanged port 631 after delayed AAAA");
    puts("PASS  stock pending LAN browse reproduces mixed and withdrawn answers");
    puts("PASS  stock cold direct Matter resolution reproduces mixed and withdrawn answers");
#endif
    puts("PASS  native Thread browse resolves Ethernet rename, withdrawal, silent expiry and restart");
    return 0;
}
