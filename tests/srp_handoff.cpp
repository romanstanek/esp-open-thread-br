// Two independent Thread SRP servers, one publisher and a cold LAN observer.
// Nexus uses one OpenThread instance per node. No physical network access.
#include <openthread/mdns.h>
#include <openthread/border_routing.h>
#include <openthread/udp.h>
#include <openthread/platform/infra_if.h>
#include <openthread/trel.h>
#include <openthread/thread_ftd.h>
#include <openthread/srp_server.h>
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"

using namespace ot;
using namespace ot::Nexus;

#include "discovered_path.hpp"
#include "srp_refresh.hpp"

static bool wired, rejectOriginal;
static unsigned expectedTtl, latestVersion = 2;
static Ip6::Address address, resolvedAddress;
static unsigned Port(unsigned version) { return wired ? 5540 : 12344 + version; }
static bool ptr, aaaa;
static unsigned srv, txt;
static bool Complete(unsigned version)
{
    return ptr && srv == Port(version) && txt == version && aaaa;
}
static const char type[] = "_demo._udp";
static const char label[] = "bench";
static const char host[] = "lab-node";

// During rapid re-opt-in the original browser retains its cache. Inspect
// every address callback, including transitions between 100 ms samples.
static struct {
    Ip6::Address previous;
    unsigned start, firstNew, oldGone, mixed;
    bool hasOld, hasNew;

    void Update(const otMdnsAddressResult &r)
    {
        bool old = false, next = false;
        for (unsigned i = 0; i < r.mAddressesLength; i++) {
            const auto &ip = AsCoreType(&r.mAddresses[i].mAddress);
            VerifyOrQuit(r.mAddresses[i].mTtl && (ip == previous || ip == address));
            bool &seen = ip == previous ? old : next;
            VerifyOrQuit(!seen);
            seen = true;
        }
        unsigned elapsed = WiredTrial::Now() - start;
        if (old && next) ++mixed;
        if (next && !firstNew) firstNew = elapsed;
        if (!old && hasOld) oldGone = elapsed;
        VerifyOrQuit(!oldGone || !old);
        hasOld = old;
        hasNew = next;
    }
} rapidCache;

static struct {
    otInstance *instance;
    bool ptr, aaaa;
    unsigned srv, txt;
} fresh;

static void Observe(Node &node, bool independent = false)
{
    auto *ot = &node.GetInstance();
    SuccessOrQuit(otMdnsSetEnabled(ot, true, 1));
    if (independent) {
        VerifyOrQuit(!fresh.instance);
        fresh.instance = ot;
    } else {
        ptr = aaaa = false;
        srv = txt = 0;
    }
    otMdnsBrowser browser{type, nullptr, 1, [](otInstance *observer, const otMdnsBrowseResult *r) {
        if (expectedTtl && r->mTtl) VerifyOrQuit(r->mTtl == expectedTtl);
        VerifyOrQuit(!strcmp(r->mServiceInstance, label));
        (observer == fresh.instance ? fresh.ptr : ptr) = r->mTtl != 0;
    }};
    otMdnsSrvResolver service{label, type, 1, [](otInstance *observer, const otMdnsSrvResult *r) {
        if (expectedTtl && r->mTtl) VerifyOrQuit(r->mTtl == expectedTtl);
        auto &port = observer == fresh.instance ? fresh.srv : srv;
        if (rejectOriginal && r->mTtl) VerifyOrQuit(r->mPort >= Port(2) && r->mPort >= port);
        if (r->mTtl) VerifyOrQuit((r->mPort >= Port(1) && r->mPort <= Port(latestVersion)) && !strcmp(r->mHostName, host));
        port = r->mTtl ? r->mPort : 0;
    }};
    otMdnsTxtResolver text{label, type, 1, [](otInstance *observer, const otMdnsTxtResult *r) {
        if (expectedTtl && r->mTtl) VerifyOrQuit(r->mTtl == expectedTtl);
        if (r->mTtl) VerifyOrQuit(r->mTxtDataLength == 4 && !memcmp(r->mTxtData, "\003v=", 3) &&
                                 r->mTxtData[3] >= '1' && r->mTxtData[3] <= '0' + latestVersion);
        auto &version = observer == fresh.instance ? fresh.txt : txt;
        if (rejectOriginal && r->mTtl) VerifyOrQuit(r->mTxtData[3] >= '2' && r->mTxtData[3] >= '0' + version);
        version = r->mTtl ? r->mTxtData[3] - '0' : 0;
    }};
    otMdnsAddressResolver ip{host, 1, [](otInstance *observer, const otMdnsAddressResult *r) {
        if (expectedTtl && r->mAddressesLength) VerifyOrQuit(r->mAddresses[0].mTtl == expectedTtl);
        if (observer == fresh.instance) {
            fresh.aaaa = r->mAddressesLength != 0;
            if (fresh.aaaa) VerifyOrQuit(r->mAddressesLength == 1 && r->mAddresses[0].mTtl &&
                                        AsCoreType(&r->mAddresses[0].mAddress) == address);
            return;
        }
        aaaa = r->mAddressesLength != 0;
        if (aaaa) resolvedAddress = AsCoreType(&r->mAddresses[0].mAddress);
        if (rapidCache.start) return rapidCache.Update(*r);
        if (aaaa) VerifyOrQuit(r->mAddressesLength == 1 && r->mAddresses[0].mTtl &&
                               otIp6IsAddressEqual(&r->mAddresses[0].mAddress, &address));
    }};
    SuccessOrQuit(otMdnsStartBrowser(ot, &browser));
    SuccessOrQuit(otMdnsStartSrvResolver(ot, &service));
    SuccessOrQuit(otMdnsStartTxtResolver(ot, &text));
    SuccessOrQuit(otMdnsStartIp6AddressResolver(ot, &ip));
}

static bool Advertised(Node &peer, const Ip6::SockAddr &server)
{
    NetworkData::Service::Iterator it(peer.GetInstance());
    NetworkData::Service::DnsSrpUnicastInfo entry;
    while (it.GetNextDnsSrpUnicastInfo(NetworkData::Service::kAddrInServerData, entry) == kErrorNone)
        if (entry.mSockAddr == server) return true;
    return false;
}

static bool Live(Node &node, unsigned version = 1)
{
    auto *ot = &node.GetInstance();
    auto *h = otSrpServerGetNextHost(ot, nullptr);
    if (!h || otSrpServerHostIsDeleted(h)) return false;
    auto *s = otSrpServerHostGetNextService(h, nullptr);
    if (!s || otSrpServerServiceIsDeleted(s)) return false;
    uint8_t count = 0;
    auto *addrs = otSrpServerHostGetAddresses(h, &count);
    VerifyOrQuit(count == 1 && otIp6IsAddressEqual(addrs, &address));
    VerifyOrQuit(!otSrpServerGetNextHost(ot, h) && !otSrpServerHostGetNextService(h, s));
    VerifyOrQuit(!strcmp(otSrpServerHostGetFullName(h), "lab-node.default.service.arpa.") &&
                 !strcmp(otSrpServerServiceGetInstanceName(s), "bench._demo._udp.default.service.arpa.") &&
                 otSrpServerServiceGetPort(s) == Port(version));
    return true;
}

static void Start(Node &node)
{
    auto *ot = &node.GetInstance();
    SuccessOrQuit(otMdnsSetEnabled(ot, true, 1));
    SuccessOrQuit(otSrpServerSetAddressMode(ot, OT_SRP_SERVER_ADDRESS_MODE_UNICAST));
    otSrpServerSetEnabled(ot, true);
}

// Keep the LAN observer on the same cache while the Thread publisher and
// replacement server exchange a real datagram using the discovered tuple.
static void Deliver(Core &sim, Node &server, Node &peer, unsigned version)
{
    VerifyOrQuit(Complete(version));
    otUdpSocket sender{}, listener{};
    otSockAddr local{};
    local.mPort = srv;
    unsigned received = 0;
    auto receive = [](void *context, otMessage *message, const otMessageInfo *info) {
        auto offset = otMessageGetOffset(message);
        uint8_t byte;
        VerifyOrQuit(otMessageGetLength(message) == offset + 1 &&
                     otMessageRead(message, offset, &byte, 1) == 1);
        VerifyOrQuit(otIp6IsAddressEqual(&info->mSockAddr, &address) &&
                     info->mSockPort == 12344 + byte && !info->mIsHostInterface);
        auto &value = *static_cast<unsigned *>(context);
        VerifyOrQuit(!value);
        value = byte;
    };
    SuccessOrQuit(otUdpOpen(&peer.GetInstance(), &listener, receive, &received));
    SuccessOrQuit(otUdpBind(&peer.GetInstance(), &listener, &local, OT_NETIF_THREAD_INTERNAL));
    auto *ot = &server.GetInstance();
    SuccessOrQuit(otUdpOpen(ot, &sender, nullptr, nullptr));
    otMessageInfo destination{};
    destination.mSockAddr = *otThreadGetMeshLocalEid(ot);
    destination.mPeerAddr = address;
    destination.mPeerPort = local.mPort;
    otMessage *message = otUdpNewMessage(ot, nullptr);
    VerifyOrQuit(message);
    uint8_t data = version;
    SuccessOrQuit(otMessageAppend(message, &data, sizeof(data)));
    SuccessOrQuit(otUdpSend(ot, &sender, message, &destination));
    sim.AdvanceTime(3000);
    VerifyOrQuit(received == version);
    SuccessOrQuit(otUdpClose(ot, &sender));
    SuccessOrQuit(otUdpClose(&peer.GetInstance(), &listener));
}

static void UpdateService(Srp::Client &client, Srp::Client::Service &service, uint8_t &value, unsigned version = 2)
{
    SuccessOrQuit(client.ClearService(service));
    // OpenThread stores an internal "appended" flag in mLease. Restore
    // the default lease request before AddService interprets it as seconds.
    service.mLease = 0;
    value = '0' + version;
    service.mPort = Port(version);
    SuccessOrQuit(client.AddService(service));
}

struct ServerReturn {
    explicit ServerReturn(Node &peer) : partition(otThreadGetPartitionId(&peer.GetInstance()))
    {
        SuccessOrQuit(prefix.FromString("fd31:42:1::/64"));
    }

    void PowerOn(Node &first)
    {
        first.SetPowered(true);
        SuccessOrQuit(otIp6SetEnabled(&first.GetInstance(), true));
        SuccessOrQuit(otThreadSetEnabled(&first.GetInstance(), true));
    }

    void Sample(Node &first, Node &peer, const Ip6::SockAddr &old, unsigned ms, bool late)
    {
        auto *ot = &first.GetInstance();
        if (!router && first.Get<Mle::Mle>().IsRouter()) {
            router = ms;
            SuccessOrQuit(otBorderRoutingInit(ot, 1, true));
            SuccessOrQuit(otBorderRoutingSetOmrConfig(ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM,
                                                     &prefix, OT_ROUTE_PREFERENCE_MED));
            SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
        }
        if (router) {
            VerifyOrQuit(first.Get<Mle::Mle>().IsRouter() && otThreadGetPartitionId(ot) == partition);
            Ip6::Prefix link, omr;
            otRoutePreference pref;
            bool usable = otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING &&
                          otBorderRoutingGetFavoredOnLinkPrefix(ot, &link) == OT_ERROR_NONE &&
                          otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref) == OT_ERROR_NONE &&
                          link.mLength == 64 && link != prefix && omr == prefix;
            if (!ready && usable) ready = ms;
            if (ready) VerifyOrQuit(usable);
            if (ready && ms == ready + (late ? 180000 : 0)) {
                optIn = ms;
                Start(first);
            }
        }
        if (!optIn) VerifyOrQuit(otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_DISABLED && !Live(first));
        if (optIn && !advertised && otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_RUNNING) {
            restored.SetAddress(first.Get<Mle::Mle>().GetMeshLocalEid());
            restored.SetPort(first.Get<Srp::Server>().GetPort());
            VerifyOrQuit(restored.GetPort() && restored.GetPort() != old.GetPort());
            if (Advertised(peer, restored)) advertised = ms;
        }
        if (advertised) VerifyOrQuit(Advertised(peer, restored));
    }

    uint32_t partition;
    Ip6::Prefix prefix;
    Ip6::SockAddr restored;
    unsigned router = 0, ready = 0, optIn = 0, advertised = 0;
};

#include "srp_pending.hpp"

static Ip6::Address PreferredAddress(Node &peer, const Ip6::Prefix &prefix)
{
    Ip6::Address selected;
    bool found = false;
    for (auto *ip = otIp6GetUnicastAddresses(&peer.GetInstance()); ip; ip = ip->mNext) {
        if (!AsCoreType(&ip->mAddress).MatchesPrefix(prefix)) continue;
        VerifyOrQuit(!found && ip->mPreferred && ip->mValid && ip->mAddressOrigin == OT_ADDRESS_ORIGIN_SLAAC);
        selected = AsCoreType(&ip->mAddress);
        found = true;
    }
    VerifyOrQuit(found);
    return selected;
}

#include "srp_cable.hpp"

// Return before the original server disappears from Network Data. The
// operator starts discovery explicitly, either on the first usable route
// sample or 180 s later. The warm browser never stops resolving.
static void AgedReturn(Core &sim, Node &peer, Node &first, Node &second, Node &lan, const Ip6::SockAddr &old,
                       const Ip6::SockAddr &replacement, Srp::Client::Service &service, uint8_t &value,
                       bool late)
{
    const unsigned power = 5000;
    auto &client = peer.Get<Srp::Client>();
    ServerReturn recovery(peer);
    unsigned removed = 0, committed = 0;
    unsigned cold = 0, warm = 0, gap = 0, updated = 0;
    Node *owner = nullptr;
    auto live = [](Node &node, unsigned version) {
        auto *ot = &node.GetInstance();
        auto *h = otSrpServerGetNextHost(ot, nullptr);
        if (!h) return false;
        VerifyOrQuit(!otSrpServerGetNextHost(ot, h));
        auto *s = otSrpServerHostGetNextService(h, nullptr);
        if (!s) return false;
        VerifyOrQuit(!otSrpServerHostGetNextService(h, s));
        if (otSrpServerServiceIsDeleted(s)) return false;
        uint16_t len;
        const uint8_t *data = otSrpServerServiceGetTxtData(s, &len);
        VerifyOrQuit(Live(node, version) && len == 4 && !memcmp(data, "\003v=", 3) && data[3] == '0' + version);
        return true;
    };
    auto complete = [](unsigned v) {
        return fresh.ptr && fresh.srv == Port(v) && fresh.txt == v && fresh.aaaa;
    };
    auto registered = [&]() {
        return client.IsRunning() && client.GetServices().GetHead() == &service &&
               service.GetState() == Srp::Client::kRegistered &&
               client.GetHostInfo().GetState() == Srp::Client::kRegistered;
    };
    first.SetPowered(false);
    for (unsigned ms = 100; ms <= 600000; ms += 100) {
        sim.AdvanceTime(100);
        VerifyOrQuit(peer.Get<Mle::Mle>().IsLeader() && second.Get<Mle::Mle>().IsRouter() &&
                     otThreadGetPartitionId(&peer.GetInstance()) == recovery.partition && Advertised(peer, replacement));
        if (ms == power) {
            VerifyOrQuit(Advertised(peer, old) && Complete(1));
            recovery.PowerOn(first);
            Node &observer = sim.CreateNode();
            sim.AdvanceTime(0);
            Observe(observer, true);
        }
        if (ms >= power) recovery.Sample(first, peer, old, ms, late);
        if (!Advertised(peer, old)) {
            if (!removed) removed = ms;
        } else VerifyOrQuit(!removed);
        bool a = recovery.optIn && live(first, 1);
        bool b = live(second, 1);
        VerifyOrQuit(!a || !b);
        if (!committed && (a || b) && registered()) {
            committed = ms;
            owner = a ? &first : &second;
        }
        if (owner) VerifyOrQuit((owner == &first ? a : b) &&
                                client.GetServerAddress() == (owner == &first ? recovery.restored : replacement));
        if (!Complete(1)) {
            gap += 100;
            warm = 0;
        } else if (gap && !warm) warm = ms;
        if (!cold && complete(1)) cold = ms;
        if (removed && recovery.advertised && committed && registered() && Complete(1) && complete(1)) break;
    }
    VerifyOrQuit(removed && recovery.advertised && committed && cold && registered() && Complete(1) && complete(1));
    VerifyOrQuit(PreferredAddress(peer, recovery.prefix) == address);
    Node &other = owner == &first ? second : first;
    auto stable = [&]() {
        VerifyOrQuit(!Advertised(peer, old) && Advertised(peer, recovery.restored) && Advertised(peer, replacement) &&
                     !live(other, 2) && client.GetServerAddress() == (owner == &first ? recovery.restored : replacement));
    };
    UpdateService(client, service, value);
    for (unsigned ms = 100; ms <= 60000; ms += 100) {
        sim.AdvanceTime(100);
        stable();
        if (registered() && live(*owner, 2) && Complete(2) && complete(2)) {
            updated = ms;
            break;
        }
    }
    VerifyOrQuit(updated);
    rejectOriginal = true;
    Deliver(sim, *owner, peer, 2);
    stable();
    VerifyOrQuit(live(*owner, 2) && Complete(2) && complete(2));
    SuccessOrQuit(client.RemoveHostAndServices(true));
    sim.AdvanceTime(15000);
    stable();
    VerifyOrQuit(!live(*owner, 2) && !ptr && !srv && !txt && !aaaa &&
                 !fresh.ptr && !fresh.srv && !fresh.txt && !fresh.aaaa);
    SuccessOrQuit(otMdnsSetEnabled(&lan.GetInstance(), false, 1));
    Observe(lan);
    sim.AdvanceTime(5000);
    stable();
    VerifyOrQuit(!live(*owner, 2) && !ptr && !srv && !txt && !aaaa);
    printf("return_ms power=%u router=%u ready=%u opt_in=%u advertised=%u removed=%u committed=%u "
           "fresh=%u warm=%u gap=%u updated=%u owner=%c\n",
           power, recovery.router, recovery.ready, recovery.optIn, recovery.advertised, removed, committed, cold, warm, gap, updated,
           owner == &first ? 'A' : 'B');
}

int main(int argc, char **argv)
{
    // Compare renewal schedules with the same DNS cache lifetime.
    unsigned lease = 0;
    unsigned delay = 315000;
    if ((argc == 3 || argc == 4) && !strcmp(argv[1], "--lease-60")) lease = 60;
    if (argc == 3 && !strcmp(argv[1], "--lease-180")) lease = 180;
    if (lease) {
        VerifyOrQuit(!OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE);
        if (!strcmp(argv[2], "330")) delay = 330000;
        else if (!strcmp(argv[2], "375")) delay = 375000;
        else VerifyOrQuit(!strcmp(argv[2], "315"));
    }
    const bool early = !OPENTHREAD_CONFIG_SRP_CLIENT_DISALLOW_SERVER_SWITCH_WITH_REGISTERED_HOST;
    unsigned drops = 0;
    for (unsigned n = 1; n <= 3; ++n) {
        char option[] = "--miss1";
        option[6] = '0' + n;
        if (argc == 2 && !strcmp(argv[1], option)) drops = n;
    }
    if (lease && argc == 4) {
        VerifyOrQuit(early && delay == 315000 && (!strcmp(argv[3], "--miss2") || !strcmp(argv[3], "--miss3")));
        drops = argv[3][6] - '0';
    }
    bool isolated = argc == 2 && !strcmp(argv[1], "--no-survivor");
    bool retry = isolated || drops || (argc == 2 && !strcmp(argv[1], "--retry"));
    if (retry || (lease && early)) {
        VerifyOrQuit(OPENTHREAD_CONFIG_SRP_CLIENT_SWITCH_SERVER_ON_FAILURE &&
                     !OPENTHREAD_CONFIG_SRP_CLIENT_DISALLOW_SERVER_SWITCH_WITH_REGISTERED_HOST &&
                     OPENTHREAD_CONFIG_SRP_CLIENT_MAX_TIMEOUT_FAILURES_TO_SWITCH_SERVER == 3);
    }
    bool late = argc == 2 && !strcmp(argv[1], "--aged-return-late");
    bool returning = late || (argc == 2 && !strcmp(argv[1], "--aged-return"));
    bool aged = argc == 2 && !strcmp(argv[1], "--aged");
    bool split = argc == 2 && !strcmp(argv[1], "--split-grants");
    bool freshGrant = argc == 2 && !strcmp(argv[1], "--wired-fresh");
    bool timedGrant = freshGrant || (argc == 2 && !strcmp(argv[1], "--wired-aged"));
    bool boundary = argc == 2 && !strcmp(argv[1], "--wired-boundary");
    wired = split || timedGrant || boundary || (argc == 2 && !strcmp(argv[1], "--wired"));
    WiredTrial trial;
    bool rapid = argc == 2 && !strcmp(argv[1], "--cable-rapid");
    bool renumber = rapid || (argc == 2 && !strcmp(argv[1], "--cable-renumber"));
    bool cable = renumber || (argc == 2 && !strcmp(argv[1], "--cable-shared"));
    bool shortTtl = argc == 3 && !strcmp(argv[2], "--ttl-60");
    EditReturn edit = EditReturn::None;
    if (argc == 2 && !strcmp(argv[1], "--pending-return")) edit = EditReturn::AfterDelivery;
    if (argc == 2 && !strcmp(argv[1], "--pending-return-150")) edit = EditReturn::Fixed;
    if (argc == 2 && !strcmp(argv[1], "--pending-expiry")) edit = EditReturn::Expiry;
    if (argc == 2 && !strcmp(argv[1], "--pending-miss1")) edit = EditReturn::MissOne;
    if (argc == 2 && !strcmp(argv[1], "--pending-miss2")) edit = EditReturn::MissTwo;
    if (argc == 2 && !strcmp(argv[1], "--pending-missed")) edit = EditReturn::MissedGoodbye;
    if (argc == 2 && !strcmp(argv[1], "--pending-reclaim")) edit = EditReturn::Reclaim;
    bool pending = edit != EditReturn::None || ((argc == 2 || shortTtl) && !strcmp(argv[1], "--pending"));
    bool deferred = (argc == 2 || shortTtl) && !strcmp(argv[1], "--deferred");
    bool warm = pending || deferred || lease || cable || retry || aged || returning || wired || (argc == 2 && !strcmp(argv[1], "--warm"));
    bool cut = warm || (argc == 2 && !strcmp(argv[1], "--power-cut"));
    bool mdnsOnly = argc == 2 && !strcmp(argv[1], "--mdns-only");
    VerifyOrQuit(argc == 1 || cut || mdnsOnly);
    Core sim;
    Node &peer = sim.CreateNode(), &first = sim.CreateNode(), &second = sim.CreateNode();
    Node &lan = sim.CreateNode();
#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
    if (cable) {
        sim.AdvanceTime(0);
        for (Node *node : {&peer, &first, &second, &lan}) otTrelSetEnabled(&node->GetInstance(), false);
    }
#endif
    peer.Form();
    sim.AdvanceTime(15000);
    VerifyOrQuit(peer.Get<Mle::Mle>().IsLeader());
    first.Join(peer, Node::kAsFtd);
    second.Join(peer, Node::kAsFtd);
    sim.AdvanceTime(200000);
    for (Node *node : {&first, &second}) {
        VerifyOrQuit(node->Get<Mle::Mle>().IsRouter());
        node->Get<BorderRouter::InfraIf>().Init(1, true);
        if (warm) {
            Ip6::Prefix prefix;
            SuccessOrQuit(prefix.FromString(renumber && node == &second ? "fd31:42:2::/64" : "fd31:42:1::/64"));
            auto *ot = &node->GetInstance();
            node->Get<BorderRouter::RoutingManager>().Init();
            SuccessOrQuit(otBorderRoutingSetOmrConfig(ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM,
                                                     &prefix, OT_ROUTE_PREFERENCE_MED));
            SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
        }
    }
    auto &client = peer.Get<Srp::Client>();
    // A rejected switch can start and finish between two 100 ms samples.
    struct Selection {
        const Ip6::SockAddr *standby = nullptr;
        unsigned start = 0, elapsed = 0, starts = 0;
    } selection;
    client.EnableAutoStartMode([](const otSockAddr *server, void *context) {
        auto &trace = *static_cast<Selection *>(context);
        if (server && trace.standby) ++trace.starts;
        if (server && trace.standby && !trace.elapsed && *trace.standby == AsCoreType(server))
            trace.elapsed = WiredTrial::Now() - trace.start;
    }, &selection);
    auto selected = [&](Node &node) {
        return client.IsRunning() && client.GetServerAddress().GetAddress() == node.Get<Mle::Mle>().GetMeshLocalEid()
            && client.GetServerAddress().GetPort() == node.Get<Srp::Server>().GetPort();
    };
    Start(first);
    sim.AdvanceTime(30000);
    VerifyOrQuit(selected(first) && first.Get<Srp::AdvertisingProxy>().IsRunning());
    SuccessOrQuit(address.FromString("fd31:42:1::123"));
    SuccessOrQuit(client.SetHostName(host));
    if (warm) {
        Ip6::Prefix prefix;
        SuccessOrQuit(prefix.FromString("fd31:42:1::/64"));
        address = PreferredAddress(peer, prefix);
        SuccessOrQuit(client.EnableAutoHostAddress());
    } else {
        SuccessOrQuit(client.SetHostAddresses(&address, 1));
    }
    if (pending || deferred) {
        expectedTtl = shortTtl ? 60 : 180;
        if (shortTtl) client.SetTtl(expectedTtl);
    }
    client.SetLeaseInterval(lease ? lease : 180);
    if (lease) {
        client.SetKeyLeaseInterval(900);
        client.SetTtl(60);
        expectedTtl = 60;
    }
    Srp::Client::Service service{};
    uint8_t value = '1';
    otDnsTxtEntry entry{"v", &value, 1};
    service.mInstanceName = label;
    service.mName = type;
    service.mPort = Port(1);
    service.mTxtEntries = &entry;
    service.mNumTxtEntries = 1;
    SuccessOrQuit(client.AddService(service));
    sim.AdvanceTime(20000);
    VerifyOrQuit(Live(first) && service.GetState() == Srp::Client::kRegistered);
    Start(second);
    sim.AdvanceTime(30000);
    VerifyOrQuit(selected(first) && Live(first) && !Live(second));
    VerifyOrQuit(second.Get<Srp::Server>().GetState() == Srp::Server::kStateRunning &&
                 second.Get<Srp::AdvertisingProxy>().IsRunning());
    const auto old = client.GetServerAddress();
    Ip6::SockAddr replacement;
    replacement.SetAddress(second.Get<Mle::Mle>().GetMeshLocalEid());
    replacement.SetPort(second.Get<Srp::Server>().GetPort());
    VerifyOrQuit(Advertised(peer, old) && Advertised(peer, replacement));
    RefreshTrace refresh{first, lan};
    if (aged) sim.SetInfraIfImpairmentHook(RefreshTrace::Observe, &refresh);
    Observe(lan);
    sim.AdvanceTime(5000);
    VerifyOrQuit(Complete(1));
    uint32_t ready = WiredTrial::Now();
    auto grant = [&](Node &node, unsigned version = 1) {
        VerifyOrQuit(Live(node, version));
        auto *h = otSrpServerGetNextHost(&node.GetInstance(), nullptr);
        auto *s = otSrpServerHostGetNextService(h, nullptr);
        otSrpServerLeaseInfo info{};
        otSrpServerServiceGetLeaseInfo(s, &info);
        VerifyOrQuit(info.mLease == lease * 1000 && info.mKeyLease == 900000 && info.mRemainingLease &&
                     otSrpServerServiceGetTtl(s) == 60);
        return info.mRemainingLease;
    };
    if (lease) {
        grant(first);
        selection.standby = &replacement;
        const auto before = client.GetCounters();
        const auto responses = otSrpServerGetResponseCounters(&first.GetInstance())->mSuccess;
        for (unsigned i = 0; i < delay / 100; ++i) {
            sim.AdvanceTime(100);
            VerifyOrQuit(Complete(1) && selected(first) && Live(first) && !Live(second) &&
                         Advertised(peer, old) && Advertised(peer, replacement));
        }
        const auto &after = client.GetCounters();
        unsigned renewals = after.mSuccess - before.mSuccess;
        VerifyOrQuit(peer.Get<Mle::Mle>().IsLeader() && first.Get<Mle::Mle>().IsRouter() &&
                     second.Get<Mle::Mle>().IsRouter() && !selection.starts && renewals && after.mTimeouts == before.mTimeouts &&
                     after.mHostAddressChanges == before.mHostAddressChanges &&
                     after.mServerChanges == before.mServerChanges &&
                     after.mTxUpdates - before.mTxUpdates == renewals &&
                     otSrpServerGetResponseCounters(&first.GetInstance())->mSuccess - responses == renewals &&
                     service.GetState() == Srp::Client::kRegistered);
        printf("lease_s=%u early=%u renewals=%u bytes=%u remaining_ms=%u\n", lease, unsigned(early),
               renewals, after.mTxTotalBytes - before.mTxTotalBytes, grant(first));
        selection.start = WiredTrial::Now();
    } else if (wired) {
        trial.Start(lan, peer, first, second, resolvedAddress);
        if (split) {
            trial.Split(sim, lan, first, second, srv);
            VerifyOrQuit(Complete(1) && selected(first) && Live(first) && !Live(second));
        } else {
            trial.Probe(sim, lan, first, srv, true);
            if (timedGrant) {
                VerifyOrQuit(WiredTrial::Now() - trial.armed < 150000);
                sim.AdvanceTime(150000 - (WiredTrial::Now() - trial.armed));
                VerifyOrQuit(Complete(1) && resolvedAddress == trial.endpoint && selected(first) &&
                             Live(first) && !Live(second) && Advertised(peer, old) && Advertised(peer, replacement));
                trial.CheckPrefixes(first);
                trial.CheckPrefixes(second);
            }
        }
    } else if (aged || returning || retry) {
        sim.AdvanceTime(315000);
        VerifyOrQuit(Complete(1) && selected(first) && Live(first) && !Live(second));
    } else if (warm) {
        Deliver(sim, second, peer, 1);
    } else {
        SuccessOrQuit(otMdnsSetEnabled(&lan.GetInstance(), false, 1));
    }

    struct Events {
        const Selection &selection;
        unsigned timeouts = 0, duplicates = 0, other = 0, beforeSwitch = 0;
    } events{selection};
    if (retry || lease || pending || deferred) {
        client.SetCallback([](otError error, const otSrpClientHostInfo *, const otSrpClientService *,
                              const otSrpClientService *, void *context) {
            auto &counts = *static_cast<Events *>(context);
            if (error == OT_ERROR_RESPONSE_TIMEOUT) {
                ++counts.timeouts;
                if (!counts.selection.starts) ++counts.beforeSwitch;
            } else if (error == OT_ERROR_DUPLICATED) ++counts.duplicates;
            else if (error != OT_ERROR_NONE) ++counts.other;
        }, &events);
    }
    if (pending || deferred) {
        selection.standby = &replacement;
        selection.start = WiredTrial::Now();
        PendingService(sim, peer, first, second, lan, old, replacement, service, value, pending, edit);
        VerifyOrQuit(selection.starts == 1 && selection.elapsed && !events.duplicates && !events.other);
        VerifyOrQuit(events.beforeSwitch == events.timeouts);
        printf("edit early=%u timeouts=%u switch_ms=%u\n", unsigned(early), events.timeouts, selection.elapsed);
        if (edit == EditReturn::Reclaim) puts("PASS  expired service reclaimed through stale caches, UDP and withdrawal");
        else puts(edit >= EditReturn::Expiry ? "PASS  service edit across power loss, two observers, UDP and expiry"
                                       : "PASS  service edit across power loss, two observers, UDP and withdrawal");
        return 0;
    }
    if (cable) {
        CableDiscovery(sim, first, second, peer, lan, old, replacement, service, renumber, rapid);
        return 0;
    }
    if (mdnsOnly) {
        // Disable publication but leave the selected unicast server in Network Data.
        SuccessOrQuit(otMdnsSetEnabled(&first.GetInstance(), false, 1));
        Observe(lan);
        for (unsigned i = 0; i < 300; ++i) {
            sim.AdvanceTime(100);
            VerifyOrQuit(selected(first) && Advertised(peer, old) && Advertised(peer, replacement));
            VerifyOrQuit(Live(first) && !Live(second) && !ptr && !srv && !txt && !aaaa);
        }
        SuccessOrQuit(otMdnsSetEnabled(&first.GetInstance(), true, 1));
        sim.AdvanceTime(10000);
        VerifyOrQuit(Complete(1) && selected(first) && Live(first) && !Live(second));
        puts("PASS  mDNS-only shutdown leaves SRP selection unchanged and restart republishes");
        return 0;
    }
    if (aged || returning || split || retry || lease) {
        VerifyOrQuit(WiredTrial::Now() - ready == delay);
        printf("cut_delay_ms=%u\n", WiredTrial::Now() - ready);
    }
    if (returning) {
        selection.standby = &replacement;
        selection.start = WiredTrial::Now();
        AgedReturn(sim, peer, first, second, lan, old, replacement, service, value, late);
        VerifyOrQuit(selection.starts == 1);
        puts("PASS  early power return preserves single SRP ownership and recovers both observers");
        return 0;
    }
    if (isolated) {
        first.SetPowered(false);
        second.SetPowered(false);
        unsigned expired = 0;
        for (unsigned ms = 100; ms <= 360000; ms += 100) {
            sim.AdvanceTime(100);
            if (!expired && !ptr && !srv && !txt && !aaaa) expired = ms;
            if (expired) VerifyOrQuit(!ptr && !srv && !txt && !aaaa);
        }
        VerifyOrQuit(expired && expired <= 180100);
        printf("expired=%u\n", expired);
        puts("PASS  no surviving router leaves no cached service");
        return 0;
    }
    if (drops) {
        // Both routers remain healthy. Consume only replies from the original SRP socket.
        struct Loss { Ip6::SockAddr source; unsigned remaining; } loss{old, drops};
        otUdpReceiver filter{};
        filter.mContext = &loss;
        filter.mHandler = [](void *context, const otMessage *, const otMessageInfo *info) {
            auto &state = *static_cast<Loss *>(context);
            if (!state.remaining || info->mPeerPort != state.source.GetPort() ||
                !otIp6IsAddressEqual(&info->mPeerAddr, &state.source.GetAddress())) return false;
            --state.remaining;
            return true;
        };
        SuccessOrQuit(otUdpAddReceiver(&peer.GetInstance(), &filter));
        selection.standby = &replacement;
        selection.start = WiredTrial::Now();
        unsigned overlap = 0, gap = 0;
        for (unsigned ms = 100; ms <= 360000; ms += 100) {
            sim.AdvanceTime(100);
            VerifyOrQuit(Advertised(peer, old) && Advertised(peer, replacement));
            VerifyOrQuit(Live(first));
            if (Live(second)) overlap += 100;
            if (!Complete(1)) gap += 100;
        }
        SuccessOrQuit(otUdpRemoveReceiver(&peer.GetInstance(), &filter));
        printf("duplicates=%u other=%u selected_first=%u\n", events.duplicates, events.other, selected(first));
        printf("miss=%u remaining=%u timeouts=%u switch=%u overlap=%u gap=%u original=%u standby=%u registered=%u\n",
               drops, loss.remaining, events.timeouts, selection.elapsed, overlap, gap, Live(first), Live(second),
               service.GetState() == Srp::Client::kRegistered);
        VerifyOrQuit(!loss.remaining && events.timeouts == drops && !events.other &&
                     events.duplicates == (drops == 3) && (selection.elapsed != 0) == (drops == 3));
        VerifyOrQuit(!overlap && !gap && selected(first) && !Live(second) &&
                     service.GetState() == Srp::Client::kRegistered);
        SuccessOrQuit(client.RemoveHostAndServices(true));
        sim.AdvanceTime(15000);
        VerifyOrQuit(!Live(first) && !Live(second) && !ptr && !srv && !txt && !aaaa);
        puts("PASS  transient response loss recovers on the original server");
        return 0;
    }
    // Observe the first attempted refresh and the leader's direct link
    // independently of the old SRP entry disappearing from Network Data.
    const auto originalRloc = first.Get<Mle::Mle>().GetRloc16();
    unsigned txAtCut = lease ? client.GetCounters().mTxUpdates : 0;
    unsigned firstTx = 0, zeroOut = 0, lost = 0;
    auto sampleLink = [&](unsigned ms) {
        if (!lease) return;
        if (!firstTx && client.GetCounters().mTxUpdates > txAtCut) firstTx = ms;
        otRouterInfo info{};
        auto status = otThreadGetRouterInfo(&peer.GetInstance(), originalRloc, &info);
        VerifyOrQuit(status == OT_ERROR_NONE || status == OT_ERROR_NOT_FOUND);
        // Link quality can fall to zero while the neighbor is still
        // considered valid. Do not count table deletion as a quality sample.
        if (status == OT_ERROR_NONE && !info.mLinkQualityOut && !zeroOut) {
            VerifyOrQuit(ms);
            zeroOut = ms;
        }
        if (status == OT_ERROR_NOT_FOUND || !info.mLinkEstablished) {
            VerifyOrQuit(ms);
            if (!lost) lost = ms;
        } else VerifyOrQuit(!lost);
    };
    sampleLink(0);
    if (aged) sim.SetInfraIfImpairmentHook(nullptr);
    if (cut) {
        if (timedGrant) {
            const uint32_t now = WiredTrial::Now();
            VerifyOrQuit(now - trial.armed == 150000);
            if (freshGrant) {
                trial.Policy(second).arm(now);
                trial.survivorRenewed = now;
            }
            printf("wired_cut age_ms=%u refreshed=%u\n", now - trial.armed, unsigned(freshGrant));
        }
        first.SetPowered(false);
    } else {
        SuccessOrQuit(otMdnsSetEnabled(&first.GetInstance(), false, 1));
        otSrpServerSetEnabled(&first.GetInstance(), false);
        VerifyOrQuit(!Live(first));
    }
    unsigned incompleteMs = 0, firstUpdate = 0;
    unsigned missingPtr = 0, missingSrv = 0, missingTxt = 0, missingAaaa = 0;
    unsigned firstGap = 0, longestGap = 0, currentGap = 0;
    unsigned removed = 0, switched = 0, committed = 0, resolved = 0;
    for (unsigned ms = 100; ms <= 600000; ms += 100) {
        sim.AdvanceTime(100);
        sampleLink(ms);
        if (aged) refresh.Sample(ms, ptr, srv, txt, aaaa);
        VerifyOrQuit(peer.Get<Mle::Mle>().IsLeader() && second.Get<Mle::Mle>().IsRouter());
        VerifyOrQuit(Advertised(peer, replacement));
        if (warm) {
            if (!ptr) missingPtr += 100;
            if (!srv) missingSrv += 100;
            if (!txt) missingTxt += 100;
            if (!aaaa) missingAaaa += 100;
            if (!Complete(1) && !Complete(2)) {
                if (!firstGap) firstGap = ms;
                incompleteMs += 100;
                currentGap += 100;
                if (currentGap > longestGap) longestGap = currentGap;
            } else {
                currentGap = 0;
            }
        }
        if (!removed && !Advertised(peer, old)) removed = ms;
        if (!switched && selected(second)) {
            switched = ms;
            if (lease) printf("timeouts_before_selection=%u\n", events.timeouts);
        }
        if (lease && switched) VerifyOrQuit(selected(second));
        if (!committed && Live(second) && service.GetState() == Srp::Client::kRegistered &&
            client.GetHostInfo().GetState() == Srp::Client::kRegistered) {
            VerifyOrQuit(switched && selected(second));
            committed = ms;
            if (lease) grant(second);
            if (warm) {
                // A new TXT value distinguishes the update from cached data.
                // Only the Thread-local variant also changes the service port.
                UpdateService(client, service, value);
                continue;
            }
            Observe(lan);
            VerifyOrQuit(!ptr && !srv && !txt && !aaaa);
        }
        if (committed && Complete(warm ? 2 : 1)) {
            if (warm) {
                if (!firstUpdate) firstUpdate = ms;
                if (service.GetState() != Srp::Client::kRegistered) continue;
            }
            resolved = ms;
            break;
        }
    }
    if (lease) {
        VerifyOrQuit(selection.starts == 1 && selection.elapsed && !events.duplicates && !events.other &&
                     resolved && (early ? (!removed && events.timeouts == 3) : switched == removed));
    }
    if (retry) {
        printf("timeouts=%u\n", events.timeouts);
        VerifyOrQuit(resolved && !removed && Advertised(peer, old) && !incompleteMs &&
                     events.timeouts == 3 && !events.duplicates && !events.other);
    }
    if (retry || (lease && early)) {
        // Keep monitoring until the obsolete entry actually leaves Network Data.
        for (unsigned ms = resolved + 100; ms <= 600000; ms += 100) {
            sim.AdvanceTime(100);
            sampleLink(ms);
            VerifyOrQuit(selected(second) && Live(second, 2) && Complete(2) && Advertised(peer, replacement));
            if (!Advertised(peer, old)) {
                removed = ms;
                break;
            }
        }
        // Network Data removal can coincide with a renewal. Preserve its
        // original timestamp and require an uninterrupted, bounded refresh.
        unsigned wait = 0;
        const auto state = service.GetState();
        const auto successes = client.GetCounters().mSuccess;
        while (service.GetState() != Srp::Client::kRegistered ||
               client.GetHostInfo().GetState() != Srp::Client::kRegistered) {
            auto renewing = [](Srp::Client::ItemState item) {
                return item == Srp::Client::kRegistered || item == Srp::Client::kToRefresh ||
                       item == Srp::Client::kRefreshing;
            };
            VerifyOrQuit(wait < 5000 && renewing(service.GetState()) && renewing(client.GetHostInfo().GetState()));
            sim.AdvanceTime(100);
            wait += 100;
            VerifyOrQuit(selected(second) && Live(second, 2) && Complete(2) &&
                         Advertised(peer, replacement) && !Advertised(peer, old));
        }
        VerifyOrQuit(events.timeouts == 3 && !events.duplicates && !events.other);
        if (wait) {
            VerifyOrQuit(client.GetCounters().mSuccess > successes);
            printf("renewal_at_removal state=%u settled_ms=%u\n", unsigned(state), wait);
        }
    }
    if (lease) {
        grant(second, 2);
        VerifyOrQuit(selection.starts == 1 && firstTx && firstTx <= switched && lost && lost <= removed);
        printf("first_tx=%u zero_out=%u link_lost=%u\n", firstTx, zeroOut, lost);
    }
    printf("removed=%u selected=%u committed=%u resolved=%u\n", removed, switched, committed, resolved);
    VerifyOrQuit(removed && resolved && selected(second));
    if (warm) {
        VerifyOrQuit(Live(second, 2) && service.GetState() == Srp::Client::kRegistered);
        if (wired) {
            VerifyOrQuit(resolvedAddress == trial.endpoint);
            trial.CheckPrefixes(second);
            if (timedGrant) {
                VerifyOrQuit(WiredTrial::Now() - trial.armed == 150000 + resolved);
                trial.TimedProbe(sim, lan, second, srv);
                VerifyOrQuit(Complete(2) && resolvedAddress == trial.endpoint && selected(second) && Live(second, 2));
                trial.Policy(second).arm(WiredTrial::Now());
                trial.Probe(sim, lan, second, srv, true, &second);
                VerifyOrQuit(Complete(2) && resolvedAddress == trial.endpoint && selected(second) && Live(second, 2));
            } else if (boundary) {
                trial.Probe(sim, lan, second, srv, true, &second);
                uint32_t age = WiredTrial::Now() - trial.armed;
                VerifyOrQuit(age < 299999);
                sim.AdvanceTime(299999 - age);
                for (bool rearm : {false, true}) {
                    VerifyOrQuit(Complete(2) && resolvedAddress == trial.endpoint && selected(second) && Live(second, 2));
                    trial.CheckPrefixes(second);
                    trial.BoundaryProbe(sim, lan, second, srv, rearm);
                }
                VerifyOrQuit(Complete(2) && resolvedAddress == trial.endpoint && selected(second) && Live(second, 2));
            } else if (split) {
                VerifyOrQuit(trial.survivorRenewed && WiredTrial::Now() - trial.survivorRenewed < 300000);
                // DNS-SD recovery cannot replace the survivor's missing grant.
                trial.Probe(sim, lan, second, srv, false);
                trial.Policy(second).arm(WiredTrial::Now());
                trial.Probe(sim, lan, second, srv, true, &second);
            } else {
                trial.Probe(sim, lan, second, srv, true, &second);
                trial.Probe(sim, lan, second, 12345, false);
                // The replacement registration must not renew the original grant.
                uint32_t age = WiredTrial::Now() - trial.armed;
                VerifyOrQuit(age < 300000);
                sim.AdvanceTime(300000 - age);
                VerifyOrQuit(Complete(2) && Live(second, 2) && resolvedAddress == trial.endpoint);
                trial.Probe(sim, lan, second, srv, false);
                trial.Policy(second).arm(WiredTrial::Now());
                trial.Probe(sim, lan, second, srv, true, &second);
                trial.Policy(second).off();
                trial.Probe(sim, lan, second, srv, false);
                trial.Policy(second).arm(WiredTrial::Now());
                trial.Probe(sim, lan, second, srv, true, &second);
            }
            SuccessOrQuit(otUdpClose(trial.publisher, &trial.listener));
        } else {
            Deliver(sim, second, peer, 2);
        }
        if (aged) refresh.Check(ready + 315000);
        if (split || aged) printf("gap first=%u longest=%u ptr=%u srv=%u txt=%u aaaa=%u\n",
                          firstGap, longestGap, missingPtr, missingSrv, missingTxt, missingAaaa);
        printf("incomplete_ms=%u first_update=%u\n", incompleteMs, firstUpdate);
        SuccessOrQuit(client.RemoveHostAndServices(true));
        sim.AdvanceTime(15000);
        VerifyOrQuit(!Live(second) && !ptr && !srv && !txt && !aaaa);
        if (lease) puts("PASS  measured SRP renewal traffic, takeover, UDP delivery and withdrawal");
        else if (retry) puts("PASS  timeout switch preserves discovery before old server removal");
        else if (split) puts("PASS  independent router grants gate both directions through expiry, revocation and SRP failover");
        else if (timedGrant) puts("PASS  timed survivor grant, rearm and withdrawal");
        else if (boundary) puts("PASS  same-router reply expiry and rearm");
        else if (wired) puts("PASS  discovered LAN UDP round trips across SRP failover and enforces grants");
        else puts("PASS  warm LAN observer follows SRP failover and updated Thread UDP endpoint");
        return 0;
    }
    VerifyOrQuit(Live(second));
    if (cut) {
        // Nexus resets the instance on power restoration. Start Thread
        // from its retained network settings without joining it again.
        first.SetPowered(true);
        SuccessOrQuit(otIp6SetEnabled(&first.GetInstance(), true));
        SuccessOrQuit(otThreadSetEnabled(&first.GetInstance(), true));
        unsigned rejoined = 0;
        while (rejoined < 200000 && !first.Get<Mle::Mle>().IsRouter()) {
            sim.AdvanceTime(100);
            rejoined += 100;
        }
        VerifyOrQuit(first.Get<Mle::Mle>().IsRouter() &&
                     otThreadGetPartitionId(&peer.GetInstance()) == otThreadGetPartitionId(&first.GetInstance()));
        printf("router_restored=%u\n", rejoined);
        first.Get<BorderRouter::InfraIf>().Init(1, true);
    }
    Start(first);
    sim.AdvanceTime(30000);
    VerifyOrQuit(selected(second) && Live(second) && !Live(first) && Complete(1));
    VerifyOrQuit(first.Get<Srp::Server>().GetState() == Srp::Server::kStateRunning);
    Ip6::SockAddr restored;
    restored.SetAddress(first.Get<Mle::Mle>().GetMeshLocalEid());
    restored.SetPort(first.Get<Srp::Server>().GetPort());
    VerifyOrQuit(Advertised(peer, restored) && Advertised(peer, replacement));
    // A stale advertisement or registration on the returning server could
    // hide behind the unchanged service. Replace it and then withdraw it.
    UpdateService(client, service, value);
    sim.AdvanceTime(15000);
    VerifyOrQuit(selected(second) && Live(second, 2) && Complete(2));
    SuccessOrQuit(client.RemoveHostAndServices(true));
    sim.AdvanceTime(15000);
    VerifyOrQuit(!Live(second) && !ptr && !srv && !txt && !aaaa);
    SuccessOrQuit(otMdnsSetEnabled(&lan.GetInstance(), false, 1));
    Observe(lan);
    sim.AdvanceTime(5000);
    VerifyOrQuit(!ptr && !srv && !txt && !aaaa);
    puts("PASS  automatic SRP handoff and cold Ethernet resolution");
}
