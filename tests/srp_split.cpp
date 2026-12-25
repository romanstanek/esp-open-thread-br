// Two independent SRP registries on one simulated Thread partition and LAN.
#include <openthread/dns_client.h>
#include <openthread/mdns.h>
#include <openthread/dnssd_server.h>
#include <openthread/srp_server.h>
#include <openthread/udp.h>
#include "net/dns_types.hpp"
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"

using namespace ot;
using namespace ot::Nexus;

#include "srp_refresh.hpp"

static const char type[] = "_demo._udp";
static const char fqdn[] = "_demo._udp.default.service.arpa.";
static const char *labels[] = {"desk", "lamp"};
static const char *hosts[] = {"left", "right"};
static const char *const subtypes[][3] = {{"_both", "_desk", nullptr}, {"_both", nullptr, nullptr}};
static const char *const subtypeNames[] = {"_both._sub._demo._udp.default.service.arpa.",
                                           "_desk._sub._demo._udp.default.service.arpa."};
static Ip6::Address addresses[2];
static Ip6::Address wiredAddress;
static unsigned lanMask;
static uint32_t maxLanTtl, lampExpired;
static uint32_t lampReturned, deskWithdrawals;
static unsigned coldMask, coldExpired;
static unsigned subtypeMasks[2];

static unsigned Index(const char *label)
{
    for (unsigned i = 0; i < 2; ++i)
        if (!strcmp(label, labels[i])) return i;
    VerifyOrQuit(false);
    return 2;
}

struct Browse {
    bool done = false;
    unsigned mask = 0;
    const char (*extras)[10] = nullptr;
    bool checkAdditional = false;
    const char *expectedName = nullptr;
};

static void CheckWired(const otDnsServiceInfo &info, unsigned index)
{
    VerifyOrQuit(info.mTtl && info.mTxtDataTtl && info.mHostAddressTtl);
    VerifyOrQuit(info.mPort == 4321 + index && !strcmp(info.mHostNameBuffer, "wired.default.service.arpa."));
    VerifyOrQuit(!info.mTxtDataTruncated && info.mTxtDataSize == 4 && !memcmp(info.mTxtData, "\003v=1", 4));
    VerifyOrQuit(otIp6IsAddressEqual(&info.mHostAddress, &wiredAddress));
}

static void Results(otError error, const otDnsBrowseResponse *response, void *context)
{
    Browse &b = *static_cast<Browse *>(context);
    VerifyOrQuit(!b.done);
    SuccessOrQuit(error);
    if (b.expectedName) {
        char name[OT_DNS_MAX_NAME_SIZE];
        SuccessOrQuit(otDnsBrowseResponseGetServiceName(response, name, sizeof(name)));
        VerifyOrQuit(!strcmp(name, b.expectedName));
    }
    for (unsigned i = 0; ; ++i) {
        char label[64];
        error = otDnsBrowseResponseGetServiceInstance(response, i, label, sizeof(label));
        if (error == OT_ERROR_NOT_FOUND) break;
        SuccessOrQuit(error);
        unsigned bit = 0;
        if (b.extras) {
            for (unsigned j = 0; j < 8; ++j)
                if (!strcmp(label, b.extras[j])) bit = 1u << (j + 2);
        }
        if (!bit) bit = 1u << Index(label);
        VerifyOrQuit(!(b.mask & bit));
        b.mask |= bit;
        if (b.checkAdditional) {
            otDnsServiceInfo info{};
            char host[128];
            uint8_t txt[32];
            info.mHostNameBuffer = host;
            info.mHostNameBufferSize = sizeof(host);
            info.mTxtData = txt;
            info.mTxtDataSize = sizeof(txt);
            SuccessOrQuit(otDnsBrowseResponseGetServiceInfo(response, label, &info));
            CheckWired(info, 0);
        }
    }
    b.done = true;
}

#ifndef STOCK_DNSSD
// The public BrowseResponse exposes labels but not their PTR lifetimes.
// Observe the DNS answer before socket dispatch, leaving the packet intact.
struct PtrTtls {
    unsigned replies = 0, answers = 0;
    uint32_t received = 0;
    uint32_t ttl[2]{}, lampTtl = 0;

    static bool Observe(void *context, const otMessage *message, const otMessageInfo *info)
    {
        if (info->mPeerPort != OPENTHREAD_CONFIG_DNSSD_SERVER_PORT) return false;
        auto &wire = *static_cast<PtrTtls *>(context);
        const auto &msg = AsCoreType(message);
        uint16_t offset = msg.GetOffset();
        Dns::Header header;
        SuccessOrQuit(msg.Read(offset, header));
        VerifyOrQuit(header.GetQuestionCount() == 1 && header.GetAnswerCount() <= 2);
        wire.answers = header.GetAnswerCount();
        wire.received = Core::Get().GetNow().GetValue();
        offset += sizeof(header);
        SuccessOrQuit(Dns::Name::ParseName(msg, offset));
        offset += sizeof(Dns::Question);
        for (unsigned i = 0; i < header.GetAnswerCount(); ++i) {
            Dns::PtrRecord ptr;
            SuccessOrQuit(Dns::Name::ParseName(msg, offset));
            SuccessOrQuit(Dns::ResourceRecord::ReadRecord(msg, offset, ptr));
            wire.ttl[i] = ptr.GetTtl();
            Dns::Name::Buffer target;
            uint16_t end = offset + ptr.GetLength();
            SuccessOrQuit(Dns::Name::ReadName(msg, offset, target));
            VerifyOrQuit(offset == end);
            if (!strcmp(target, "lamp._demo._udp.default.service.arpa.")) wire.lampTtl = ptr.GetTtl();
        }
        ++wire.replies;
        return false;
    }
};

static void AgedBrowse(Core &sim, otInstance *observer, otInstance *server, otDnsQueryConfig config)
{
    // Inject a single timestamped LAN answer into a warm native browser,
    // then leave the publisher silent. Neither record receives a refresh.
    otMdnsBrowser browser{"_aged._udp", "_both", 1, [](otInstance *, const otMdnsBrowseResult *) {}};
    SuccessOrQuit(otMdnsStartBrowser(server, &browser));
    auto *msg = AsCoreType(server).Get<MessagePool>().Allocate(Message::kTypeOther);
    VerifyOrQuit(msg);
    Dns::Header header;
    header.Clear();
    header.SetType(Dns::Header::kTypeResponse);
    header.SetAnswerCount(2);
    SuccessOrQuit(msg->Append(header));
    for (const char *target : {"desk._aged._udp.local.", "lamp._aged._udp.local."}) {
        SuccessOrQuit(Dns::Name::AppendName("_both._sub._aged._udp.local.", *msg));
        Dns::PtrRecord ptr;
        ptr.Init();
        ptr.SetTtl(10);
        ptr.SetLength(strlen(target) + 1);
        SuccessOrQuit(msg->Append(ptr));
        SuccessOrQuit(Dns::Name::AppendName(target, *msg));
    }
    otPlatMdnsAddressInfo source{};
    SuccessOrQuit(AsCoreType(&source.mAddress).FromString("fe80::4567"));
    source.mPort = 5353;
    source.mInfraIfIndex = 1;
    uint32_t start = sim.GetNow().GetValue();
    otPlatMdnsHandleReceive(server, msg, false, &source);

    config.mResponseTimeout = 12000;
    config.mMaxTxAttempts = 1;
    auto browse = [&](unsigned elapsed, bool live) {
        PtrTtls wire;
        otUdpReceiver tap{};
        tap.mHandler = PtrTtls::Observe;
        tap.mContext = &wire;
        SuccessOrQuit(otUdpAddReceiver(observer, &tap));
        Browse result;
        result.expectedName = "_both._sub._aged._udp.default.service.arpa.";
        SuccessOrQuit(otDnsClientBrowse(observer, result.expectedName, Results, &result, &config));
        sim.AdvanceTime(elapsed);
        SuccessOrQuit(otUdpRemoveReceiver(observer, &tap));
        VerifyOrQuit(wire.replies == 1 && wire.answers == (live ? 2u : 0u));
        VerifyOrQuit(result.done && result.mask == (live ? 3u : 0u));
        VerifyOrQuit((wire.received - start < 10000) == live);
        return wire;
    };
    auto fresh = browse(8000, true);
    auto aged = browse(3000, true);
    auto expired = browse(7000, false);
    printf("aged PTR fresh=%u,%u replay=%u,%u expired=%u,%u\n", fresh.ttl[0], fresh.ttl[1],
           aged.ttl[0], aged.ttl[1], expired.ttl[0], expired.ttl[1]);
    for (unsigned i = 0; i < 2; ++i) {
        VerifyOrQuit(fresh.ttl[i] && fresh.ttl[i] <= 10);
        VerifyOrQuit(aged.ttl[i] && aged.ttl[i] <= 2);
        VerifyOrQuit(!expired.ttl[i]);
    }
    SuccessOrQuit(otMdnsStopBrowser(server, &browser));
}
#endif

static void WiredOnly(Core &sim, otInstance *lan, otInstance *observer, otInstance *server, otDnsQueryConfig config)
{
    // No SRP registry has this type. Both names must be discovered over
    // Ethernet, including on the first browse with an empty proxy cache.
    constexpr char service[] = "_wired._udp.default.service.arpa.";
    otMdnsHost host{};
    host.mHostName = "wired";
    SuccessOrQuit(wiredAddress.FromString("fd31:42:2::15"));
    host.mAddresses = &wiredAddress;
    host.mAddressesLength = 1;
    SuccessOrQuit(otMdnsRegisterHost(lan, &host, 0, nullptr));
    otMdnsService entries[2]{};
    uint8_t txt[] = {3, 'v', '=', '1'};
    for (unsigned i = 0; i < 2; ++i) {
        auto &entry = entries[i];
        entry.mServiceType = "_wired._udp";
        entry.mHostName = host.mHostName;
        entry.mServiceInstance = labels[i];
        entry.mPort = 4321 + i;
        entry.mTxtData = txt;
        entry.mTxtDataLength = sizeof(txt);
        SuccessOrQuit(otMdnsRegisterService(lan, &entry, i + 1, nullptr));
    }
    sim.AdvanceTime(5000);
    config.mResponseTimeout = 12000;
    config.mMaxTxAttempts = 1;
    Browse both;
    SuccessOrQuit(otDnsClientBrowse(observer, service, Results, &both, &config));
    sim.AdvanceTime(8000);
    VerifyOrQuit(both.done);
    printf("wired-only mask=%u\n", both.mask);
#ifdef STOCK_DNSSD
    VerifyOrQuit(both.mask == 1 || both.mask == 2);
#else
    VerifyOrQuit(both.mask == 3);
#endif
    // Both instances must resolve independently, including the label
    // omitted by the original responder.
    for (unsigned i = 0; i < 2; ++i) {
        unsigned index = i;
        auto resolve = [](otError error, const otDnsServiceResponse *answer, void *context) {
            SuccessOrQuit(error);
            auto &expected = *static_cast<unsigned *>(context);
            otDnsServiceInfo info{};
            char name[128];
            uint8_t text[32];
            info.mHostNameBuffer = name;
            info.mHostNameBufferSize = sizeof(name);
            info.mTxtData = text;
            info.mTxtDataSize = sizeof(text);
            SuccessOrQuit(otDnsServiceResponseGetServiceInfo(answer, &info));
            CheckWired(info, expected);
            expected = 2;
        };
        SuccessOrQuit(otDnsClientResolveServiceAndHostAddress(observer, labels[i], service, resolve, &index, &config));
        sim.AdvanceTime(8000);
        VerifyOrQuit(index == 2);
    }
    SuccessOrQuit(otMdnsUnregisterService(lan, &entries[1]));
    sim.AdvanceTime(5000);
    Browse singles[4];
    for (auto &single : singles) {
        single.checkAdditional = true;
        SuccessOrQuit(otDnsClientBrowse(observer, service, Results, &single, &config));
    }
    sim.AdvanceTime(8000);
    for (auto &single : singles) VerifyOrQuit(single.done && single.mask == 1);
    SuccessOrQuit(otMdnsUnregisterService(lan, &entries[0]));
    SuccessOrQuit(otMdnsUnregisterHost(lan, &host));
    sim.AdvanceTime(5000);
    Browse empty;
    SuccessOrQuit(otDnsClientBrowse(observer, service, Results, &empty, &config));
    sim.AdvanceTime(700);
    VerifyOrQuit(!empty.done && otDnssdGetNextQuery(server, nullptr));
#ifndef STOCK_DNSSD
    // The collector has returned this query to the native resolver. A
    // later application handler never subscribed and must not get cleanup.
    auto unexpected = [](void *, const char *) { VerifyOrQuit(false, "late application callback"); };
    otDnssdQuerySetCallbacks(server, unexpected, unexpected, nullptr);
#endif
    // The collection window comes out of the six-second proxy timeout.
    sim.AdvanceTime(5200);
    VerifyOrQuit(!empty.done);
    sim.AdvanceTime(300);
    VerifyOrQuit(empty.done && !empty.mask && !otDnssdGetNextQuery(server, nullptr));
#ifndef STOCK_DNSSD
    otDnssdQuerySetCallbacks(server, nullptr, nullptr, nullptr);
    // A new subscription for the same type may be owned by the application.
    // Its result must not complete the older native request or cancel it.
    Browse native, application;
    SuccessOrQuit(otDnsClientBrowse(observer, service, Results, &native, &config));
    sim.AdvanceTime(700);
    struct Counts { unsigned subscribed, unsubscribed; } counts{};
    auto subscribe = [](void *ctx, const char *) { ++static_cast<Counts *>(ctx)->subscribed; };
    auto unsubscribe = [](void *ctx, const char *) { ++static_cast<Counts *>(ctx)->unsubscribed; };
    otDnssdQuerySetCallbacks(server, subscribe, unsubscribe, &counts);
    SuccessOrQuit(otDnsClientBrowse(observer, service, Results, &application, &config));
    sim.AdvanceTime(200);
    VerifyOrQuit(counts.subscribed == 1 && !counts.unsubscribed && !native.done && !application.done);
    otDnssdServiceInstanceInfo answer{};
    answer.mFullName = "desk._wired._udp.default.service.arpa.";
    answer.mHostName = "wired.default.service.arpa.";
    answer.mAddresses = &wiredAddress;
    answer.mAddressNum = 1;
    answer.mPort = 4321;
    answer.mTxtData = txt;
    answer.mTxtLength = sizeof(txt);
    answer.mTtl = 60;
    application.checkAdditional = true;
    otDnssdQueryHandleDiscoveredServiceInstance(server, service, &answer);
    sim.AdvanceTime(5000);
    VerifyOrQuit(application.done && application.mask == 1 && !native.done);
    sim.AdvanceTime(300);
    VerifyOrQuit(native.done && !native.mask && !otDnssdGetNextQuery(server, nullptr));
    VerifyOrQuit(counts.subscribed == 1 && counts.unsubscribed == 1);
    otDnssdQuerySetCallbacks(server, nullptr, nullptr, nullptr);
    puts("PASS  late application handler owns only its new browse during native proxy timeout");
#endif
    puts("PASS  LAN-only browse retains single-answer details and clears both withdrawals");
}

struct Resolution {
    unsigned expected;
    bool done;
};

static void CheckUnrelated(const otDnssdCounters &before, const otDnssdCounters &after)
{
    VerifyOrQuit(after.mNameErrorResponse == before.mNameErrorResponse &&
                 after.mServerFailureResponse == before.mServerFailureResponse &&
                 after.mFormatErrorResponse == before.mFormatErrorResponse &&
                 after.mNotImplementedResponse == before.mNotImplementedResponse &&
                 after.mOtherResponse == before.mOtherResponse);
    const auto &a = before.mUpstreamDnsCounters;
    const auto &b = after.mUpstreamDnsCounters;
    VerifyOrQuit(a.mQueries == b.mQueries && a.mResponses == b.mResponses && a.mFailures == b.mFailures);
}

static void Resolved(otError error, const otDnsServiceResponse *response, void *context)
{
    Resolution &r = *static_cast<Resolution *>(context);
    VerifyOrQuit(!r.done);
    SuccessOrQuit(error);
    otDnsServiceInfo info{};
    uint8_t text[32];
    char name[128];
    info.mHostNameBuffer = name;
    info.mHostNameBufferSize = sizeof(name);
    info.mTxtData = text;
    info.mTxtDataSize = sizeof(text);
    SuccessOrQuit(otDnsServiceResponseGetServiceInfo(response, &info));
    VerifyOrQuit(info.mTtl && info.mHostAddressTtl && info.mTxtDataTtl && !info.mTxtDataTruncated);
    VerifyOrQuit(info.mPort == 12345 + r.expected && otIp6IsAddressEqual(&info.mHostAddress, &addresses[r.expected]));
    VerifyOrQuit(!strcmp(name, r.expected ? "right.default.service.arpa." : "left.default.service.arpa."));
    VerifyOrQuit(info.mTxtDataSize == 4 && !memcmp(text, "\003v=", 3) && text[3] == '1' + r.expected);
    r.done = true;
}

static void CheckGrant(Node &router, uint32_t ttl = 180)
{
    auto *host = otSrpServerGetNextHost(&router.GetInstance(), nullptr);
    VerifyOrQuit(host && !otSrpServerHostIsDeleted(host));
    auto *service = otSrpServerHostGetNextService(host, nullptr);
    VerifyOrQuit(service && !otSrpServerServiceIsDeleted(service));
    otSrpServerLeaseInfo info{};
    otSrpServerServiceGetLeaseInfo(service, &info);
    VerifyOrQuit(info.mLease == 180000 && info.mKeyLease == 900000 && info.mRemainingLease > 0);
    VerifyOrQuit(otSrpServerServiceGetTtl(service) == ttl);
}

#include "split_capture.hpp"

static unsigned LiveMask(Node &node, uint32_t *lampRemaining = nullptr)
{
    auto *ot = &node.GetInstance();
    unsigned mask = 0;
    for (auto *h = otSrpServerGetNextHost(ot, nullptr); h; h = otSrpServerGetNextHost(ot, h)) {
        if (otSrpServerHostIsDeleted(h)) continue;
        auto *s = otSrpServerHostGetNextService(h, nullptr);
        VerifyOrQuit(s && !otSrpServerServiceIsDeleted(s) && !otSrpServerHostGetNextService(h, s));
        unsigned i = otSrpServerServiceGetPort(s) - 12345;
        VerifyOrQuit(i < 2 && !(mask & (1u << i)));
        VerifyOrQuit(!strcmp(otSrpServerHostGetFullName(h), i ? "right.default.service.arpa." :
                                                               "left.default.service.arpa."));
        if (i == 1 && lampRemaining) {
            otSrpServerLeaseInfo lease{};
            otSrpServerServiceGetLeaseInfo(s, &lease);
            VerifyOrQuit(lease.mLease == 180000 && otSrpServerServiceGetTtl(s) == 180);
            *lampRemaining = lease.mRemainingLease;
        }
        mask |= 1u << i;
    }
    return mask;
}

int main(int argc, char **argv)
{
    const bool expiry = argc == 2 && !strcmp(argv[1], "--takeover-expiry");
    const bool takeover = expiry || (argc == 2 && !strcmp(argv[1], "--split-takeover"));
    const bool shortTtl = argc == 2 && !strcmp(argv[1], "--miss-goodbye-30");
    const bool missed = shortTtl || (argc == 2 && !strcmp(argv[1], "--miss-goodbye"));
    const uint32_t lampTtl = shortTtl ? 30 : 180;
    const bool wire = argc == 2 && !strcmp(argv[1], "--split-wire");
    const bool bounded = takeover || wire || missed || (argc == 2 && !strcmp(argv[1], "--bounded-lease"));
    VerifyOrQuit(argc == 1 || bounded);
#ifdef STOCK_DNSSD
    VerifyOrQuit(!bounded);
#endif
    Core sim;
    Node &reader = sim.CreateNode();
    Node *routers[] = {&sim.CreateNode(), &sim.CreateNode()};
    Node *publishers[] = {&sim.CreateNode(), &sim.CreateNode()};
    Node &lan = sim.CreateNode();
    reader.Form();
    sim.AdvanceTime(15000);
    VerifyOrQuit(reader.Get<Mle::Mle>().IsLeader());
    for (auto *router : routers) router->Join(reader, Node::kAsFtd);
    sim.AdvanceTime(200000);
    for (auto *node : publishers) node->Join(reader, Node::kAsFed);
    sim.AdvanceTime(30000);
    otDnsQueryConfig configs[2]{};
    auto *observer = &reader.GetInstance();
    auto &lamp = publishers[1]->Get<Srp::Client>();
    auto lampUses = [&](Node &node) {
        return lamp.IsRunning() && lamp.GetServerAddress().GetAddress() == node.Get<Mle::Mle>().GetMeshLocalEid()
            && lamp.GetServerAddress().GetPort() == node.Get<Srp::Server>().GetPort();
    };
    if (takeover) lamp.EnableAutoStartMode(nullptr, nullptr);
    for (unsigned i = 0; i < 2; ++i) {
        auto &node = *routers[i];
        VerifyOrQuit(node.Get<Mle::Mle>().IsRouter());
        node.Get<BorderRouter::InfraIf>().Init(1, true);
        if (wire) otMdnsSetAutoEnableMode(&node.GetInstance(), false);
        SuccessOrQuit(otMdnsSetEnabled(&node.GetInstance(), !wire, 1));
        auto &server = node.Get<Srp::Server>();
        SuccessOrQuit(server.SetAddressMode(Srp::Server::kAddressModeUnicast));
        if (!takeover || i == 1) server.SetEnabled(true);
        configs[i] = *otDnsClientGetDefaultConfig(observer);
        configs[i].mServerSockAddr.mAddress = node.Get<Mle::Mle>().GetMeshLocalEid();
        configs[i].mServerSockAddr.mPort = OPENTHREAD_CONFIG_DNSSD_SERVER_PORT;
        configs[i].mServiceMode = OT_DNS_SERVICE_MODE_SRV_TXT;
    }
    sim.AdvanceTime(30000);
    // Only lamp auto-selects. Bring up desk's pinned server after selection.
    if (takeover) {
        VerifyOrQuit(lampUses(*routers[1]));
        routers[0]->Get<Srp::Server>().SetEnabled(true);
        sim.AdvanceTime(30000);
    }
    Srp::Client::Service services[2]{};
    const uint8_t versions[] = {'1', '2'};
    otDnsTxtEntry entries[2] = {{"v", versions, 1}, {"v", versions + 1, 1}};
    for (unsigned i = 0; i < 2; ++i) {
        auto &server = routers[i]->Get<Srp::Server>();
        VerifyOrQuit(server.GetState() == Srp::Server::kStateRunning);
        Ip6::SockAddr target;
        target.SetAddress(routers[i]->Get<Mle::Mle>().GetMeshLocalEid());
        target.SetPort(server.GetPort());
        auto &client = publishers[i]->Get<Srp::Client>();
        if (bounded) {
            client.SetLeaseInterval(180);
            client.SetKeyLeaseInterval(900);
            if (i == 1 && shortTtl) client.SetTtl(lampTtl);
        }
        if (!takeover || !i) SuccessOrQuit(client.Start(target));
        else VerifyOrQuit(client.GetServerAddress() == target);
        SuccessOrQuit(addresses[i].FromString(i ? "fd31:42:1::2" : "fd31:42:1::1"));
        SuccessOrQuit(client.SetHostName(hosts[i]));
        SuccessOrQuit(client.SetHostAddresses(&addresses[i], 1));
        auto &s = services[i];
        s.mName = type;
        if (!wire) s.mSubTypeLabels = subtypes[i];
        s.mInstanceName = labels[i];
        s.mPort = 12345 + i;
        s.mTxtEntries = &entries[i];
        s.mNumTxtEntries = 1;
        SuccessOrQuit(client.AddService(s));
    }
    sim.AdvanceTime(20000);
    for (auto &s : services) VerifyOrQuit(s.GetState() == Srp::Client::kRegistered);
    if (wire) {
        SplitCapture{routers, lan}.Run(sim, *publishers[1]);
        return 0;
    }
    RefreshTrace trace{*routers[1], lan, "lamp._demo._udp.local.", "right.local."};
    if (missed) sim.SetInfraIfImpairmentHook(RefreshTrace::Observe, &trace);
    SuccessOrQuit(otMdnsSetEnabled(&lan.GetInstance(), true, 1));
    otMdnsBrowser browser{type, nullptr, 1, [](otInstance *, const otMdnsBrowseResult *r) {
        unsigned bit = 1u << Index(r->mServiceInstance);
        if (bit == 1 && !r->mTtl) ++deskWithdrawals;
        if (bit == 2 && r->mTtl && lampExpired && !lampReturned) lampReturned = Core::Get().GetNow().GetValue();
        if (bit == 2 && !r->mTtl) lampExpired = Core::Get().GetNow().GetValue();
        if (r->mTtl > maxLanTtl) maxLanTtl = r->mTtl;
        if (r->mTtl) lanMask |= bit;
        else lanMask &= ~bit;
    }};
    SuccessOrQuit(otMdnsStartBrowser(&lan.GetInstance(), &browser));
    // Observe subtype membership independently of the base-type browser.
    otMdnsBrowser subtypeBrowsers[2]{};
    for (unsigned j = 0; j < 2; ++j) {
        subtypeBrowsers[j] = {type, subtypes[0][j], 1, [](otInstance *, const otMdnsBrowseResult *r) {
            VerifyOrQuit(r->mSubTypeLabel && !strcmp(r->mServiceType, type));
            unsigned index = !strcmp(r->mSubTypeLabel, subtypes[0][0]) ? 0 : 1;
            VerifyOrQuit(!strcmp(r->mSubTypeLabel, subtypes[0][index]));
            unsigned bit = 1u << Index(r->mServiceInstance);
            if (r->mTtl) subtypeMasks[index] |= bit;
            else subtypeMasks[index] &= ~bit;
        }};
        SuccessOrQuit(otMdnsStartBrowser(&lan.GetInstance(), &subtypeBrowsers[j]));
    }
    sim.AdvanceTime(5000);
    VerifyOrQuit(lanMask == 3 && subtypeMasks[0] == 3 && subtypeMasks[1] == 1);
    if (takeover) {
        auto check = [&](unsigned server, unsigned mask) {
            auto *config = &configs[server];
            for (const char *name : {fqdn, subtypeNames[0], subtypeNames[1]}) {
                Browse query;
                query.expectedName = name;
                SuccessOrQuit(otDnsClientBrowse(observer, name, Results, &query, config));
                sim.AdvanceTime(3000);
                VerifyOrQuit(query.done && query.mask == (name == subtypeNames[1] ? 1u : mask));
            }
            for (unsigned i = 0; i < 2; ++i) {
                if (!(mask & (1u << i))) continue;
                Resolution result{i, false};
                SuccessOrQuit(otDnsClientResolveServiceAndHostAddress(observer, labels[i], fqdn, Resolved,
                                                                     &result, config));
                sim.AdvanceTime(8000);
                VerifyOrQuit(result.done);
            }
            VerifyOrQuit(lanMask == mask && subtypeMasks[0] == mask && subtypeMasks[1] == 1 && !deskWithdrawals);
        };
        check(0, 3);
        check(1, 3);
        VerifyOrQuit(LiveMask(*routers[0]) == 1 && LiveMask(*routers[1]) == 2 && !lampExpired);
        auto *right = &routers[1]->GetInstance();
        SuccessOrQuit(otMdnsSetEnabled(right, false, 1));
        otSrpServerSetEnabled(right, false);
        unsigned selected = 0, committed = 0;
        for (unsigned ms = 100; ms <= 60000; ms += 100) {
            sim.AdvanceTime(100);
            unsigned mask = LiveMask(*routers[0]);
            VerifyOrQuit((mask & 1) && !LiveMask(*routers[1]) && !deskWithdrawals);
            if (!selected && lampUses(*routers[0])) selected = ms;
            if (!committed && mask == 3 && services[1].GetState() == Srp::Client::kRegistered) committed = ms;
            if (committed && lanMask == 3 && subtypeMasks[0] == 3) break;
        }
        VerifyOrQuit(selected && selected <= committed && lampUses(*routers[0]) && lanMask == 3 &&
                     subtypeMasks[0] == 3 && !lampExpired);
        printf("takeover selected_ms=%u committed_ms=%u\n", selected, committed);
        check(0, 3);
        // The warm observer may still have both pre-cut PTRs. A new LAN
        // node must discover both before the original publisher returns.
        auto *cold = &sim.CreateNode().GetInstance();
        SuccessOrQuit(otMdnsSetEnabled(cold, true, 1));
        otMdnsBrowser fresh{type, nullptr, 1, [](otInstance *, const otMdnsBrowseResult *r) {
            unsigned bit = 1u << Index(r->mServiceInstance);
            if (bit == 1 && !r->mTtl) ++deskWithdrawals;
            if (bit == 2 && !r->mTtl) coldExpired = Core::Get().GetNow().GetValue();
            if (r->mTtl) coldMask |= bit;
            else coldMask &= ~bit;
        }};
        SuccessOrQuit(otMdnsStartBrowser(cold, &fresh));
        sim.AdvanceTime(5000);
        VerifyOrQuit(coldMask == 3 && !lampExpired && !otMdnsIsEnabled(right) && !LiveMask(*routers[1]));
        SuccessOrQuit(otMdnsSetEnabled(right, true, 1));
        otSrpServerSetEnabled(right, true);
        sim.AdvanceTime(30000);
        VerifyOrQuit(routers[1]->Get<Srp::Server>().GetState() == Srp::Server::kStateRunning);
        check(0, 3);
        check(1, 3);
        VerifyOrQuit(LiveMask(*routers[0]) == 3 && !LiveMask(*routers[1]) && lampUses(*routers[0]) &&
                     !lampExpired && !coldExpired);
        auto &desk = publishers[0]->Get<Srp::Client>();
        auto lampTx = lamp.GetCounters().mTxUpdates;
        auto deskTx = desk.GetCounters().mTxUpdates;
        if (expiry) {
            // Stop renewal without sending an SRP deletion. Desk must retain
            // both its subtype and shared service type across lamp's expiry.
            uint32_t remaining = 0;
            VerifyOrQuit(LiveMask(*routers[0], &remaining) == 3 && remaining > 1 && remaining <= 180000);
            lampExpired = lampReturned = coldExpired = 0;
            const uint32_t stopped = sim.GetNow().GetValue();
            lamp.Stop();
            sim.AdvanceTime(remaining - 1);
            VerifyOrQuit(LiveMask(*routers[0]) == 3 && lanMask == 3 && coldMask == 3 &&
                         !lampExpired && !coldExpired && !deskWithdrawals);
            sim.AdvanceTime(1);
            if (LiveMask(*routers[0]) == 3) sim.AdvanceTime(1);
            VerifyOrQuit(LiveMask(*routers[0]) == 1);
            const uint32_t expired = sim.GetNow().GetValue();
            sim.AdvanceTime(2000);
            VerifyOrQuit(lampExpired >= expired && coldExpired >= expired && lanMask == 1 && coldMask == 1);
            // Ask both responders at the same instant, within the 10 s proxy TTL cap.
            Browse results[2];
            for (unsigned i = 0; i < 2; ++i)
                SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &results[i], &configs[i]));
            sim.AdvanceTime(8000);
            for (auto &result : results) VerifyOrQuit(result.done && result.mask == 1);
            printf("expiry remaining_ms=%u expired_ms=%u warm_ms=%u cold_ms=%u\n",
                   remaining, expired - stopped, lampExpired - expired, coldExpired - expired);
        } else {
            SuccessOrQuit(lamp.RemoveHostAndServices(true));
            sim.AdvanceTime(15000);
        }
        // A missing PTR alone cannot exclude a cached direct resolution.
        auto missing = [](otError error, const otDnsServiceResponse *response, void *context) {
            bool &done = *static_cast<bool *>(context);
            VerifyOrQuit(!done);
            otDnsServiceInfo info{};
            SuccessOrQuit(error);
            VerifyOrQuit(otDnsServiceResponseGetServiceInfo(response, &info) == OT_ERROR_NOT_FOUND);
            done = true;
        };
        bool absent[2]{};
        for (unsigned i = 0; i < 2; ++i)
            SuccessOrQuit(otDnsClientResolveServiceAndHostAddress(observer, labels[1], fqdn, missing,
                                                                 &absent[i], &configs[i]));
        sim.AdvanceTime(8000);
        VerifyOrQuit(absent[0] && absent[1]);
        if (expiry) sim.AdvanceTime(180000);
        check(0, 1);
        check(1, 1);
        VerifyOrQuit(LiveMask(*routers[0]) == 1 && !LiveMask(*routers[1]) && coldMask == 1);
        SuccessOrQuit(otMdnsStopBrowser(cold, &fresh));
        if (expiry) {
            VerifyOrQuit(!lamp.IsRunning() && !lamp.IsAutoStartModeEnabled() && !lampReturned &&
                         lamp.GetCounters().mTxUpdates == lampTx && desk.GetCounters().mTxUpdates > deskTx);
            puts("PASS  silent lamp expires on survivor while desk renews after gateway return");
        } else puts("PASS  lamp joins desk on survivor and withdraws independently after gateway return");
        return 0;
    }
    if (bounded) {
        CheckGrant(*routers[0]);
        CheckGrant(*routers[1], lampTtl);
        auto checkBrowses = [&](unsigned mask) {
            for (auto &config : configs) {
                Browse result;
                SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &result, &config));
                sim.AdvanceTime(5000);
                VerifyOrQuit(result.done && result.mask == mask && lanMask == mask);
            }
        };
        checkBrowses(3);
        sim.AdvanceTime(181000);
        CheckGrant(*routers[0]);
        CheckGrant(*routers[1], lampTtl);
        checkBrowses(3);
        trace.suppress = missed;
        const auto start = sim.GetNow().GetValue();
        SuccessOrQuit(publishers[1]->Get<Srp::Client>().RemoveHostAndServices(true));
        if (missed) {
            sim.AdvanceTime(1000);
            VerifyOrQuit(!otSrpServerGetNextHost(&routers[1]->GetInstance(), nullptr));
            VerifyOrQuit(lanMask == 3 && !lampExpired);
            for (const auto &record : trace.records)
                VerifyOrQuit(record.last && record.ttl && record.ttl <= lampTtl);
            const auto &ptr = trace.records[0];
            const auto expiry = ptr.last + 1000 * ptr.ttl;
#ifndef STOCK_DNSSD
            // A new DNS-SD browse need not share the LAN observer's
            // long-lived PTR cache. Check both while the cache is stale.
            auto query = [&](unsigned i, unsigned elapsed) {
                const auto now = sim.GetNow().GetValue() - start;
                VerifyOrQuit(elapsed >= now);
                sim.AdvanceTime(elapsed - now);
                PtrTtls wire;
                otUdpReceiver tap{};
                tap.mHandler = PtrTtls::Observe;
                tap.mContext = &wire;
                SuccessOrQuit(otUdpAddReceiver(observer, &tap));
                Browse result;
                SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &result, &configs[i]));
                sim.AdvanceTime(5000);
                SuccessOrQuit(otUdpRemoveReceiver(observer, &tap));
                printf("during_loss at=%u server=%u thread=%u lan=%u lamp_ttl=%u\n",
                       elapsed, i, result.mask, lanMask, wire.lampTtl);
                VerifyOrQuit(result.done && lanMask == 3 && wire.replies == 1);
                VerifyOrQuit((result.mask & 1) && ((result.mask & 2) != 0) == (wire.lampTtl > 0));
                VerifyOrQuit(wire.lampTtl <= 10 && (!i || result.mask == 1));
                VerifyOrQuit(start + elapsed < expiry);
                VerifyOrQuit(wire.lampTtl <= (expiry - start - elapsed + 999) / 1000);
            };
            for (unsigned elapsed : {1000u, 6000u, 16000u, 31000u, 61000u, 91000u}) {
                if (start + elapsed + 5000 >= expiry) break;
                query(elapsed == 6000 ? 1 : 0, elapsed);
            }
#endif
            VerifyOrQuit(expiry > sim.GetNow().GetValue());
            sim.AdvanceTime(expiry - sim.GetNow().GetValue() - 1);
            VerifyOrQuit(lanMask == 3 && !lampExpired);
            sim.AdvanceTime(1001);
            printf("lost goodbye mask=%u ttl=%u retained_ms=%u skew_ms=%d\n", trace.goodbyes,
                   ptr.ttl, lampExpired - start, static_cast<int>(lampExpired - expiry));
            printf("lamp ptr_count=%u\n", ptr.positives);
            VerifyOrQuit(ptr.ttl == lampTtl && trace.goodbyes == 15 && lampExpired == expiry);
            VerifyOrQuit(lanMask == 1);
            CheckGrant(*routers[0]);
            checkBrowses(1);
            sim.SetInfraIfImpairmentHook(nullptr);
            puts("PASS  lost lamp goodbye ages out of the LAN browser while desk renews");
            return 0;
        }
        sim.AdvanceTime(15000);
        checkBrowses(1);
        sim.AdvanceTime(181000);
        CheckGrant(*routers[0]);
        VerifyOrQuit(!otSrpServerGetNextHost(&routers[1]->GetInstance(), nullptr));
        checkBrowses(1);
        VerifyOrQuit(maxLanTtl > 0 && maxLanTtl <= 180);
        puts("PASS  split renewal and sustained absence after explicit lamp removal");
        return 0;
    }
    WiredOnly(sim, &lan.GetInstance(), observer, &routers[0]->GetInstance(), configs[0]);
#ifndef STOCK_DNSSD
    AgedBrowse(sim, observer, &routers[0]->GetInstance(), configs[0]);
#endif
    for (unsigned i = 0; i < 2; ++i) {
        const auto &counters = *otDnssdGetCounters(&routers[i]->GetInstance());
        const auto &other = *otDnssdGetCounters(&routers[1-i]->GetInstance());
        auto before = counters;
        const auto untouched = other;
        auto checkCounters = [&]() {
            CheckUnrelated(before, counters);
            CheckUnrelated(untouched, other);
            VerifyOrQuit(other.mSuccessResponse == untouched.mSuccessResponse &&
                         other.mResolvedBySrp == untouched.mResolvedBySrp);
        };
        Browse b;
        SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &b, &configs[i]));
        sim.AdvanceTime(10000);
        printf("server=%u thread=%u lan=%u\n", i, b.mask, lanMask);
        VerifyOrQuit(b.done && counters.mResolvedBySrp == before.mResolvedBySrp + 1);
        VerifyOrQuit(counters.mSuccessResponse == before.mSuccessResponse + 1);
        checkCounters();
#ifdef STOCK_DNSSD
        VerifyOrQuit(b.mask == (1u << i));
#else
        VerifyOrQuit(lanMask == 3 && b.mask == 3);
#endif
        // Both SRP registries contain the shared subtype. The desk-only
        // control must never leak lamp, even through lamp's own server.
        for (unsigned j = 0; j < 2; ++j) {
            Browse sub;
            sub.expectedName = subtypeNames[j];
            before = counters;
            SuccessOrQuit(otDnsClientBrowse(observer, sub.expectedName, Results, &sub, &configs[i]));
            sim.AdvanceTime(10000);
            printf("subtype server=%u name=%s thread=%u lan=%u\n", i, subtypes[0][j], sub.mask, subtypeMasks[j]);
            VerifyOrQuit(sub.done && counters.mSuccessResponse == before.mSuccessResponse + 1);
            VerifyOrQuit(counters.mResolvedBySrp == before.mResolvedBySrp + (j == 0 || i == 0));
            checkCounters();
            VerifyOrQuit(subtypeMasks[j] == (j ? 1u : 3u));
#ifdef STOCK_DNSSD
            VerifyOrQuit(sub.mask == (j ? 1u : 1u << i));
#else
            VerifyOrQuit(sub.mask == subtypeMasks[j]);
#endif
        }
        for (unsigned j = 0; j < 2; ++j) {
            Resolution result{j, false};
            before = counters;
            SuccessOrQuit(otDnsClientResolveServiceAndHostAddress(observer, labels[j], fqdn,
                                                                 Resolved, &result, &configs[i]));
            sim.AdvanceTime(10000);
            const unsigned successes = counters.mSuccessResponse - before.mSuccessResponse;
            const unsigned local = counters.mResolvedBySrp - before.mResolvedBySrp;
            printf("servicehost server=%u label=%s success=%u srp=%u\n", i, labels[j], successes, local);
            VerifyOrQuit(result.done && successes && (i == j ? local == successes : local == 0));
            checkCounters();
        }
    }
    for (auto &sub : subtypeBrowsers)
        SuccessOrQuit(otMdnsStopBrowser(&lan.GetInstance(), &sub));
#ifdef STOCK_DNSSD
    puts("PASS  pinned Thread browsers see only their local registration");
#else
    auto *server = &routers[0]->GetInstance();
    auto checkQueue = [server](unsigned expected) {
        unsigned count = 0;
        for (auto *q = otDnssdGetNextQuery(server, nullptr); q; q = otDnssdGetNextQuery(server, q)) {
            char name[OT_DNS_MAX_NAME_SIZE];
            VerifyOrQuit(otDnssdGetQueryTypeAndName(q, &name) == OT_DNSSD_QUERY_TYPE_BROWSE);
            VerifyOrQuit(!strcmp(name, fqdn) || !strcmp(name, subtypeNames[0]));
            ++count;
        }
        VerifyOrQuit(count == expected);
    };
    // Overlapping browsers on the same type must not steal a callback
    // or miss the second cached result.
    Browse overlap[4];
    for (auto &b : overlap)
        SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &b, &configs[0]));
    bool busy = false;
    auto reject = [](otError err, const otDnsBrowseResponse *, void *ctx) {
        VerifyOrQuit(err == OT_ERROR_FAILED);
        *static_cast<bool *>(ctx) = true;
    };
    auto *stats = otDnssdGetCounters(&routers[0]->GetInstance());
    unsigned failures = stats->mServerFailureResponse;
    SuccessOrQuit(otDnsClientBrowse(observer, fqdn, reject, &busy, &configs[0]));
    sim.AdvanceTime(200);
    checkQueue(4);
    sim.AdvanceTime(1800);
    checkQueue(0);
    VerifyOrQuit(busy && stats->mServerFailureResponse == failures + 1);
    for (auto &b : overlap) VerifyOrQuit(b.done && b.mask == 3);
    // A base browse, two matching subtype browses and a filtered browse
    // share the same collector pool. Never mix their membership sets.
    Browse concurrent[4];
    const char *queries[] = {fqdn, subtypeNames[0], "_BoTh._SuB._demo._udp.default.service.arpa.", subtypeNames[1]};
    for (unsigned j = 0; j < 4; ++j) {
        concurrent[j].expectedName = queries[j];
        SuccessOrQuit(otDnsClientBrowse(observer, queries[j], Results, &concurrent[j], &configs[0]));
    }
    sim.AdvanceTime(2000);
    checkQueue(0);
    for (unsigned j = 0; j < 4; ++j)
        VerifyOrQuit(concurrent[j].done && concurrent[j].mask == (j == 3 ? 1u : 3u));
    // A custom handler installed after submission did not subscribe to
    // this request and must never get a spurious unsubscribe.
    Browse pending;
    SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &pending, &configs[0]));
    sim.AdvanceTime(100);
    VerifyOrQuit(!pending.done);
    auto unexpected = [](void *, const char *) { VerifyOrQuit(false); };
    checkQueue(1);
    otDnssdQuerySetCallbacks(server, unexpected, unexpected, nullptr);
    sim.AdvanceTime(1000);
    checkQueue(0);
    VerifyOrQuit(pending.done && pending.mask == 3);
    otDnssdQuerySetCallbacks(server, nullptr, nullptr, nullptr);
    Browse down;
    SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &down, &configs[0]));
    sim.AdvanceTime(100);
    VerifyOrQuit(!down.done);
    checkQueue(1);
    SuccessOrQuit(otPlatInfraIfStateChanged(server, 1, false));
    sim.AdvanceTime(1000);
    checkQueue(0);
    VerifyOrQuit(otMdnsIsEnabled(server) && down.done && down.mask == 1);
    SuccessOrQuit(otPlatInfraIfStateChanged(server, 1, true));
    sim.AdvanceTime(2000);
    // Tear down the LAN socket during a pending query. No remote record
    // should escape after the session ends, even if it was cached.
    Browse stopped;
    SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &stopped, &configs[0]));
    sim.AdvanceTime(100);
    VerifyOrQuit(!stopped.done);
    checkQueue(1);
    SuccessOrQuit(otMdnsSetEnabled(&routers[0]->GetInstance(), false, 1));
    // Restart before the pending query's original deadline.
    SuccessOrQuit(otMdnsSetEnabled(&routers[0]->GetInstance(), true, 1));
    sim.AdvanceTime(2000);
    checkQueue(0);
    VerifyOrQuit(stopped.done && stopped.mask == 1);
    sim.AdvanceTime(5000);
    Browse restarted;
    SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &restarted, &configs[0]));
    sim.AdvanceTime(2000);
    VerifyOrQuit(restarted.done && restarted.mask == 3);
    SuccessOrQuit(publishers[1]->Get<Srp::Client>().RemoveHostAndServices(true));
    sim.AdvanceTime(15000);
    VerifyOrQuit(lanMask == 1);
    Browse after;
    SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &after, &configs[0]));
    sim.AdvanceTime(2000);
    VerifyOrQuit(after.done && after.mask == 1);
    // More distinct LAN answers than the bounded collector can hold
    // must not look like a successful but incomplete browse.
    SuccessOrQuit(otMdnsStopBrowser(&lan.GetInstance(), &browser));
    otMdnsService extra{};
    extra.mHostName = "overflow";
    extra.mServiceType = type;
    extra.mPort = 32123;
    char names[9][10];
    for (unsigned i = 0; i < 9; ++i) {
        snprintf(names[i], sizeof(names[i]), "extra%u", i);
        extra.mServiceInstance = names[i];
        SuccessOrQuit(otMdnsRegisterService(&lan.GetInstance(), &extra, i, nullptr));
    }
    sim.AdvanceTime(5000);
    busy = false;
    SuccessOrQuit(otDnsClientBrowse(observer, fqdn, reject, &busy, &configs[0]));
    sim.AdvanceTime(2000);
    VerifyOrQuit(busy && stats->mServerFailureResponse == failures + 2);
    checkQueue(0);
    // Removing just the ninth name must admit all eight remote PTRs
    // alongside the local desk, without duplicates or silent truncation.
    extra.mServiceInstance = names[8];
    SuccessOrQuit(otMdnsUnregisterService(&lan.GetInstance(), &extra));
    sim.AdvanceTime(5000);
    Browse full;
    full.extras = names;
    SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &full, &configs[0]));
    sim.AdvanceTime(2000);
    VerifyOrQuit(full.done && full.mask == (1u | (0xffu << 2)));
    checkQueue(0);
    for (unsigned i = 0; i < 8; ++i) {
        extra.mServiceInstance = names[i];
        SuccessOrQuit(otMdnsUnregisterService(&lan.GetInstance(), &extra));
    }
    sim.AdvanceTime(5000);
    Browse recovered;
    SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &recovered, &configs[0]));
    sim.AdvanceTime(2000);
    VerifyOrQuit(recovered.done && recovered.mask == 1);
    // Withdraw the last local registration while DNS-SD is still
    // collecting. Its earlier looped-back LAN advertisement must not
    // resurrect the withdrawn service when the response is finalized.
    Browse withdrawn, withdrawnSubtype;
    SuccessOrQuit(otDnsClientBrowse(observer, fqdn, Results, &withdrawn, &configs[0]));
    SuccessOrQuit(otDnsClientBrowse(observer, subtypeNames[0], Results, &withdrawnSubtype, &configs[0]));
    sim.AdvanceTime(100);
    checkQueue(2);
    VerifyOrQuit(!withdrawn.done && !withdrawnSubtype.done && otSrpServerGetNextHost(server, nullptr));
    routers[0]->Get<Srp::Server>().SetEnabled(false);
    VerifyOrQuit(!otSrpServerGetNextHost(server, nullptr) && otMdnsIsEnabled(server));
    checkQueue(2);
    sim.AdvanceTime(2000);
    checkQueue(0);
    VerifyOrQuit(withdrawn.done && !withdrawn.mask);
    VerifyOrQuit(withdrawnSubtype.done && !withdrawnSubtype.mask);
    puts("PASS  split registrations merge on both routers and withdrawals clear remote answers");
#endif
}
