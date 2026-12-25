// Thread client -> OT DNS-SD server -> discovery proxy -> fake LAN DNS-SD
// platform, from the pinned OT unit harness. The proxy keeps no cache, so
// every stale LAN result must be dropped at the platform callback boundary.
#include <openthread/platform/dnssd.h>
#define main upstream_discovery_main
#define otPlatDnssdStartBrowser UpstreamStartBrowser
#define otPlatDnssdStopBrowser UpstreamStopBrowser
#define otPlatDnssdStartSrvResolver UpstreamStartSrvResolver
#define otPlatDnssdStopSrvResolver UpstreamStopSrvResolver
#define otPlatDnssdStartTxtResolver UpstreamStartTxtResolver
#define otPlatDnssdStopTxtResolver UpstreamStopTxtResolver
#define otPlatDnssdStartIp6AddressResolver UpstreamStartIp6AddressResolver
#define otPlatDnssdStopIp6AddressResolver UpstreamStopIp6AddressResolver
#include "test_dnssd_discovery_proxy.cpp"
#undef otPlatDnssdStopIp6AddressResolver
#undef otPlatDnssdStartIp6AddressResolver
#undef otPlatDnssdStopTxtResolver
#undef otPlatDnssdStartTxtResolver
#undef otPlatDnssdStopSrvResolver
#undef otPlatDnssdStartSrvResolver
#undef otPlatDnssdStopBrowser
#undef otPlatDnssdStartBrowser
#undef main

// The upstream fake insists on interface 1. Record the interface each
// request really names so a switch to another interface stays observable.
static uint32_t sStartIf, sStopIf;

#define FORWARD(call, type, seen)                                  \
    void otPlatDnssd##call(otInstance *instance, const type *request) \
    {                                                              \
        type copy = *request;                                      \
        seen = copy.mInfraIfIndex;                                 \
        copy.mInfraIfIndex = kInfraIfIndex;                        \
        Upstream##call(instance, &copy);                           \
    }
FORWARD(StartBrowser, otPlatDnssdBrowser, sStartIf)
FORWARD(StopBrowser, otPlatDnssdBrowser, sStopIf)
FORWARD(StartSrvResolver, otPlatDnssdSrvResolver, sStartIf)
FORWARD(StopSrvResolver, otPlatDnssdSrvResolver, sStopIf)
FORWARD(StartTxtResolver, otPlatDnssdTxtResolver, sStartIf)
FORWARD(StopTxtResolver, otPlatDnssdTxtResolver, sStopIf)
FORWARD(StartIp6AddressResolver, otPlatDnssdAddressResolver, sStartIf)
FORWARD(StopIp6AddressResolver, otPlatDnssdAddressResolver, sStopIf)

static constexpr uint32_t kLive = 300, kGone = 0, kOtherIf = 2;
static const char *kType = "_printer._tcp";
static const char *kDomainType = "_printer._tcp.default.service.arpa.";
static const uint8_t kTxt[] = {4, 'p', 'd', 'l', '='};

// Start and stop counts for browser, SRV, TXT and AAAA. IPv4 and generic
// record queries are never expected here.
static bool Calls(unsigned b, unsigned bStop, unsigned srv, unsigned srvStop, unsigned txt, unsigned txtStop,
                  unsigned aaaa, unsigned aaaaStop)
{
    return sStartBrowserInfo.mCallCount == b && sStopBrowserInfo.mCallCount == bStop &&
           sStartSrvResolverInfo.mCallCount == srv && sStopSrvResolverInfo.mCallCount == srvStop &&
           sStartTxtResolverInfo.mCallCount == txt && sStopTxtResolverInfo.mCallCount == txtStop &&
           sStartIp6AddrResolverInfo.mCallCount == aaaa && sStopIp6AddrResolverInfo.mCallCount == aaaaStop &&
           !sStartIp4AddrResolverInfo.mCallCount && !sStopIp4AddrResolverInfo.mCallCount &&
           !sStartRecordQuerierInfo.mCallCount && !sStopRecordQuerierInfo.mCallCount;
}

static void Found(otPlatDnssdBrowseCallback callback, const char *instance, uint32_t ttl, uint32_t ifIndex)
{
    Dnssd::BrowseResult result;
    result.mServiceType = kType;
    result.mSubTypeLabel = nullptr;
    result.mServiceInstance = instance;
    result.mTtl = ttl;
    result.mInfraIfIndex = ifIndex;
    InvokeBrowserCallback(callback, result);
    AdvanceTime(10);
}

static void Service(otPlatDnssdSrvCallback callback, const char *instance, const char *host, uint32_t ttl,
                uint32_t ifIndex, uint16_t port = 631)
{
    Dnssd::SrvResult result;
    result.mServiceInstance = instance;
    result.mServiceType = kType;
    result.mHostName = host;
    result.mPort = port;
    result.mPriority = result.mWeight = 0;
    result.mTtl = ttl;
    result.mInfraIfIndex = ifIndex;
    InvokeSrvResolverCallback(callback, result);
    AdvanceTime(10);
}

static void Text(otPlatDnssdTxtCallback callback, const char *instance, uint32_t ttl, uint32_t ifIndex,
                 const uint8_t *data = kTxt, uint16_t length = sizeof(kTxt))
{
    Dnssd::TxtResult result;
    result.mServiceInstance = instance;
    result.mServiceType = kType;
    result.mTxtData = data;
    result.mTxtDataLength = length;
    result.mTtl = ttl;
    result.mInfraIfIndex = ifIndex;
    InvokeTxtResolverCallback(callback, result);
    AdvanceTime(10);
}

// One entry per address, each with its own TTL.
static void Address(otPlatDnssdAddressCallback callback, const char *host, const char *first, uint32_t firstTtl,
                 const char *second, uint32_t secondTtl, uint32_t ifIndex)
{
    Dnssd::AddressAndTtl entries[2];
    Dnssd::AddressResult result;
    SuccessOrQuit(AsCoreType(&entries[0].mAddress).FromString(first));
    entries[0].mTtl = firstTtl;
    if (second) {
        SuccessOrQuit(AsCoreType(&entries[1].mAddress).FromString(second));
        entries[1].mTtl = secondTtl;
    }
    result.mHostName = host;
    result.mInfraIfIndex = ifIndex;
    result.mAddresses = entries;
    result.mAddressesLength = second ? 2 : 1;
    InvokeIp6AddrResolverCallback(callback, result);
    AdvanceTime(10);
}

static void Browse(Dns::Client &client)
{
    memset(&sBrowseInfo, 0, sizeof(sBrowseInfo));
    ResetPlatDnssdApiInfo();
    sStartIf = sStopIf = 0;
    SuccessOrQuit(client.Browse(kDomainType, BrowseCallback, sInstance));
    AdvanceTime(10);
}

// A proxy stop answers with whatever was collected. That may name the
// instance, never a port or address the LAN did not confirm for it.
static void CheckPartialAnswer(uint16_t instances)
{
    VerifyOrQuit(sBrowseInfo.mCallbackCount == 1);
    VerifyOrQuit(sBrowseInfo.mError == (instances ? kErrorNone : kErrorNotFound));
    VerifyOrQuit(sBrowseInfo.mNumInstances == instances);
    VerifyOrQuit(sBrowseInfo.mServiceInfo.mPort == 0);
    VerifyOrQuit(AsCoreType(&sBrowseInfo.mServiceInfo.mHostAddress).IsUnspecified());
}

#ifdef __APPLE__
#include "mac_reverse.hpp"
#include "mac_matter_lookup.hpp"
#endif

int main(int argc, char **argv)
{
#ifndef __APPLE__
    (void)argv;
    VerifyOrQuit(argc == 1);
#else
    int resultFd = -1;
    const bool pauseLookup = argc == 3 && !strcmp(argv[1], "--matter-local-pause");
    if (pauseLookup || (argc == 3 && !strcmp(argv[1], "--matter-local"))) {
        // Upstream unit logs include queried labels. Export only the
        // verified synthetic endpoint after client and proxy teardown.
        resultFd = dup(STDOUT_FILENO);
        if (resultFd < 0 || !freopen("/dev/null", "w", stdout)) return 1;
        alarm(10);
    }
#endif
    InitTest();
    auto &srpServer = sInstance->Get<Srp::Server>();
    auto &srpClient = sInstance->Get<Srp::Client>();
    auto &client = sInstance->Get<Dns::Client>();
    SuccessOrQuit(srpServer.SetAddressMode(Srp::Server::kAddressModeUnicast));
    srpServer.SetEnabled(true);
    AdvanceTime(10000);
    VerifyOrQuit(srpServer.GetState() == Srp::Server::kStateRunning);
    // The DNS client learns the border router address from the SRP client.
    srpClient.EnableAutoStartMode(nullptr, nullptr);
    AdvanceTime(2000);
    VerifyOrQuit(srpClient.IsRunning());
    // Keep client retransmissions out of the proxy's six second timeout.
    Dns::Client::QueryConfig config;
    config.Clear();
    config.mResponseTimeout = 120 * 1000;
    config.mNat64Mode = OT_DNS_NAT64_DISALLOW;
    client.SetDefaultConfig(config);
    Ip6::Address live;
    SuccessOrQuit(live.FromString("fd00::1"));

    // Mirror the manual firmware path. SRP alone must not initiate a LAN
    // browse. Only signal link up after the socket backend is ready.
    SuccessOrQuit(otBorderRoutingInit(sInstance, kInfraIfIndex, false));
    VerifyOrQuit(otBorderRoutingGetState(sInstance) == OT_BORDER_ROUTING_STATE_DISABLED);
    Browse(client);
    CheckPartialAnswer(0);
    VerifyOrQuit(Calls(0, 0, 0, 0, 0, 0, 0, 0));
    SuccessOrQuit(otPlatInfraIfStateChanged(sInstance, kInfraIfIndex, true));
    AdvanceTime(10);
    VerifyOrQuit(otBorderRoutingGetState(sInstance) == OT_BORDER_ROUTING_STATE_DISABLED);

#ifdef __APPLE__
    if (resultFd >= 0) {
        MatterLookup lookup = {};
        bool consistent = MacMatterLookup(client, argv[2], lookup, pauseLookup ? resultFd : -1);
        FinalizeTest();
        VerifyOrQuit(sHeapAllocatedPtrs.IsEmpty());
        if (!consistent) return 3;
        return dprintf(resultFd, "RESOLVED %s %u\n", lookup.ip, static_cast<unsigned>(lookup.port)) < 0;
    }
    if (argc == 3 && !strcmp(argv[1], "--mac-local")) {
        MacReverse(client, argv[2]);
        FinalizeTest();
        VerifyOrQuit(sHeapAllocatedPtrs.IsEmpty());
        return 0;
    }
    VerifyOrQuit(argc == 1);
#endif

    // Service removal. "office" left the LAN while "studio" stays.
    Browse(client);
    VerifyOrQuit(Calls(1, 0, 0, 0, 0, 0, 0, 0) && sStartIf == kInfraIfIndex);
    VerifyOrQuit(sStartBrowserInfo.ServiceTypeMatches(kType));
    otPlatDnssdBrowseCallback browse = sStartBrowserInfo.mCallback;
    Found(browse, "office", kGone, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 0, 0, 0, 0, 0, 0, 0) && !sBrowseInfo.mCallbackCount);
    Found(browse, "studio", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 0, 0, 0, 0, 0));
    VerifyOrQuit(sStartSrvResolverInfo.ServiceInstanceMatches("studio"));
    otPlatDnssdSrvCallback srv = sStartSrvResolverInfo.mCallback;
    // A cached record of the removed instance or a goodbye must not advance.
    Service(srv, "office", "old-desk", kLive, kInfraIfIndex);
    Service(srv, "studio", "old-desk", kGone, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 0, 0, 0, 0, 0));
    Service(srv, "studio", "desk", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 0, 0, 0));
    otPlatDnssdTxtCallback txt = sStartTxtResolverInfo.mCallback;
    Text(txt, "office", kLive, kInfraIfIndex);
    Text(txt, "studio", kGone, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 0, 0, 0));
    Text(txt, "studio", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 1, 1, 0));
    VerifyOrQuit(sStartIp6AddrResolverInfo.HostNameMatches("desk"));
    otPlatDnssdAddressCallback aaaa = sStartIp6AddrResolverInfo.mCallback;
    // Withdrawn addresses alone and the removed host's address are no answer.
    Address(aaaa, "desk", "fd00::dead", kGone, nullptr, 0, kInfraIfIndex);
    Address(aaaa, "old-desk", "fd00::dead", kLive, nullptr, 0, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 1, 1, 0) && !sBrowseInfo.mCallbackCount);
    Address(aaaa, "desk", "fd00::dead", kGone, "fd00::1", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 1, 1, 1));
    VerifyOrQuit(sBrowseInfo.mCallbackCount == 1);
    SuccessOrQuit(sBrowseInfo.mError);
    VerifyOrQuit(sBrowseInfo.mNumInstances == 1 && StringMatch(sBrowseInfo.mInstanceLabel, "studio"));
    VerifyOrQuit(StringMatch(sBrowseInfo.mServiceInfo.mHostNameBuffer, "desk.default.service.arpa."));
    VerifyOrQuit(sBrowseInfo.mServiceInfo.mPort == 631);
    VerifyOrQuit(AsCoreType(&sBrowseInfo.mServiceInfo.mHostAddress) == live);
    VerifyOrQuit(sBrowseInfo.mServiceInfo.mTtl <= kCappedTtl && sBrowseInfo.mServiceInfo.mHostAddressTtl <= kCappedTtl);

    // Late LAN results after the answer start nothing and reach no client.
    Found(browse, "office", kLive, kInfraIfIndex);
    Service(srv, "studio", "old-desk", kLive, kInfraIfIndex);
    Text(txt, "studio", kLive, kInfraIfIndex);
    Address(aaaa, "desk", "fd00::dead", kLive, nullptr, 0, kInfraIfIndex);
    AdvanceTime(7000);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 1, 1, 1) && sBrowseInfo.mCallbackCount == 1);

    // Resolving the removed instance asks the LAN again instead of reusing
    // anything seen above, then times out without a service.
    ResetPlatDnssdApiInfo();
    sResolveServiceInfo.Reset();
    SuccessOrQuit(client.ResolveService("office", kDomainType, ServiceCallback, sInstance));
    AdvanceTime(10);
    VerifyOrQuit(Calls(0, 0, 1, 0, 0, 0, 0, 0));
    VerifyOrQuit(sStartSrvResolverInfo.ServiceInstanceMatches("office"));
    srv = sStartSrvResolverInfo.mCallback;
    Service(srv, "office", "old-desk", kGone, kInfraIfIndex);
    VerifyOrQuit(Calls(0, 0, 1, 0, 0, 0, 0, 0) && !sResolveServiceInfo.mCallbackCount);
    AdvanceTime(7000);
    VerifyOrQuit(Calls(0, 0, 1, 1, 0, 0, 0, 0));
    VerifyOrQuit(sResolveServiceInfo.mCallbackCount == 1 && sResolveServiceInfo.mError != kErrorNone);
    VerifyOrQuit(sResolveServiceInfo.mInfo.mPort == 0 && sResolveServiceInfo.mNumHostAddresses == 0);
    Service(srv, "office", "old-desk", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(0, 0, 1, 1, 0, 0, 0, 0) && sResolveServiceInfo.mCallbackCount == 1);

    // Interface changes. A result from another interface is not ours.
    Browse(client);
    browse = sStartBrowserInfo.mCallback;
    Found(browse, "studio", kLive, kOtherIf);
    VerifyOrQuit(Calls(1, 0, 0, 0, 0, 0, 0, 0));
    Found(browse, "studio", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 0, 0, 0, 0, 0));
    srv = sStartSrvResolverInfo.mCallback;
    // Link loss ends the lookup. The pending SRV never reaches the client.
    SuccessOrQuit(otPlatInfraIfStateChanged(sInstance, kInfraIfIndex, false));
    AdvanceTime(10);
    VerifyOrQuit(Calls(1, 1, 1, 1, 0, 0, 0, 0) && sStopIf == kInfraIfIndex);
    CheckPartialAnswer(1);
    Service(srv, "studio", "desk", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 1, 0, 0, 0, 0) && sBrowseInfo.mCallbackCount == 1);
    // While the link is down a lookup is answered empty without LAN work.
    Browse(client);
    VerifyOrQuit(Calls(0, 0, 0, 0, 0, 0, 0, 0));
    CheckPartialAnswer(0);
    Found(browse, "studio", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(0, 0, 0, 0, 0, 0, 0, 0));
    // Link recovery does not revive results requested before the outage.
    SuccessOrQuit(otPlatInfraIfStateChanged(sInstance, kInfraIfIndex, true));
    AdvanceTime(10);
    Found(browse, "studio", kLive, kInfraIfIndex);
    Service(srv, "studio", "desk", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(0, 0, 0, 0, 0, 0, 0, 0) && sBrowseInfo.mCallbackCount == 1);

    // Moving to another interface stops work on the old one, and only the
    // new interface can answer afterwards.
    Browse(client);
    VerifyOrQuit(Calls(1, 0, 0, 0, 0, 0, 0, 0) && sStartIf == kInfraIfIndex);
    Found(sStartBrowserInfo.mCallback, "studio", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 0, 0, 0, 0, 0));
    srv = sStartSrvResolverInfo.mCallback;
    SuccessOrQuit(otBorderRoutingInit(sInstance, kOtherIf, true));
    AdvanceTime(10);
    VerifyOrQuit(Calls(1, 1, 1, 1, 0, 0, 0, 0) && sStopIf == kInfraIfIndex);
    CheckPartialAnswer(1);
    Browse(client);
    VerifyOrQuit(Calls(1, 0, 0, 0, 0, 0, 0, 0) && sStartIf == kOtherIf);
    browse = sStartBrowserInfo.mCallback;
    Service(srv, "studio", "desk", kLive, kInfraIfIndex);
    Found(browse, "studio", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 0, 0, 0, 0, 0, 0, 0) && !sBrowseInfo.mCallbackCount);
    Found(browse, "studio", kLive, kOtherIf);
    VerifyOrQuit(Calls(1, 1, 1, 0, 0, 0, 0, 0) && sStartIf == kOtherIf && sStopIf == kOtherIf);
    srv = sStartSrvResolverInfo.mCallback;

    // A LAN DNS-SD restart drops its own resolvers. Nothing requested
    // before it may answer during or after the restart.
    sDnssdState = OT_PLAT_DNSSD_STOPPED;
    otPlatDnssdStateHandleStateChange(sInstance);
    AdvanceTime(10);
    VerifyOrQuit(Calls(1, 1, 1, 0, 0, 0, 0, 0));
    CheckPartialAnswer(1);
    Service(srv, "studio", "desk", kLive, kOtherIf);
    sDnssdState = OT_PLAT_DNSSD_READY;
    otPlatDnssdStateHandleStateChange(sInstance);
    AdvanceTime(10);
    Service(srv, "studio", "desk", kLive, kOtherIf);
    VerifyOrQuit(Calls(1, 1, 1, 0, 0, 0, 0, 0) && sBrowseInfo.mCallbackCount == 1);
    // A replacement advertises the same instance on a different port and
    // host. Inject the old answers while each matching resolver is active.
    static const uint8_t replacement[] = {5, 'v', 'e', 'r', '=', '2'};
    Browse(client);
    Found(sStartBrowserInfo.mCallback, "studio", kLive, kOtherIf);
    srv = sStartSrvResolverInfo.mCallback;
    Service(srv, "studio", "desk", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 0, 0, 0, 0, 0) && !sBrowseInfo.mCallbackCount);
    Service(srv, "studio", "new-desk", 9, kOtherIf, 8631);
    txt = sStartTxtResolverInfo.mCallback;
    Text(txt, "studio", kLive, kInfraIfIndex);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 0, 0, 0) && !sBrowseInfo.mCallbackCount);
    Text(txt, "studio", 7, kOtherIf, replacement, sizeof(replacement));
    VerifyOrQuit(sStartIp6AddrResolverInfo.HostNameMatches("new-desk"));
    aaaa = sStartIp6AddrResolverInfo.mCallback;
    Address(aaaa, "new-desk", "fd00::1", kLive, nullptr, 0, kInfraIfIndex);
    Address(aaaa, "desk", "fd00::1", kLive, nullptr, 0, kOtherIf);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 1, 1, 0) && !sBrowseInfo.mCallbackCount);
    Address(aaaa, "new-desk", "fd00::2", 5, nullptr, 0, kOtherIf);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 1, 1, 1) && sStartIf == kOtherIf && sStopIf == kOtherIf);
    VerifyOrQuit(sBrowseInfo.mCallbackCount == 1 && sBrowseInfo.mNumInstances == 1);
    SuccessOrQuit(sBrowseInfo.mError);
    const auto &info = sBrowseInfo.mServiceInfo;
    VerifyOrQuit(StringMatch(sBrowseInfo.mInstanceLabel, "studio"));
    VerifyOrQuit(StringMatch(info.mHostNameBuffer, "new-desk.default.service.arpa."));
    VerifyOrQuit(info.mPort == 8631 && info.mTtl == 9);
    VerifyOrQuit(info.mTxtDataTtl == 7 && !info.mTxtDataTruncated && info.mTxtDataSize == sizeof(replacement));
    VerifyOrQuit(!memcmp(info.mTxtData, replacement, sizeof(replacement)));
    SuccessOrQuit(live.FromString("fd00::2"));
    VerifyOrQuit(AsCoreType(&info.mHostAddress) == live && info.mHostAddressTtl == 5);

    // Drop the same interface during AAAA resolution. The client may
    // receive confirmed SRV/TXT, but never an address from after the stop.
    Browse(client);
    Found(sStartBrowserInfo.mCallback, "studio", kLive, kOtherIf);
    Service(sStartSrvResolverInfo.mCallback, "studio", "new-desk", 9, kOtherIf, 8631);
    Text(sStartTxtResolverInfo.mCallback, "studio", 7, kOtherIf, replacement, sizeof(replacement));
    auto lateAddress = sStartIp6AddrResolverInfo.mCallback;
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 1, 1, 0) && !sBrowseInfo.mCallbackCount);
    SuccessOrQuit(otPlatInfraIfStateChanged(sInstance, kOtherIf, false));
    AdvanceTime(10);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 1, 1, 1) && sStopIf == kOtherIf);
    VerifyOrQuit(sBrowseInfo.mCallbackCount == 1 && info.mPort == 8631);
    VerifyOrQuit(AsCoreType(&info.mHostAddress).IsUnspecified());
    SuccessOrQuit(otPlatInfraIfStateChanged(sInstance, kOtherIf, true));
    AdvanceTime(10);
    Address(lateAddress, "new-desk", "fd00::2", 5, nullptr, 0, kOtherIf);
    VerifyOrQuit(sBrowseInfo.mCallbackCount == 1 && AsCoreType(&info.mHostAddress).IsUnspecified());
    Browse(client);
    Found(sStartBrowserInfo.mCallback, "studio", kLive, kOtherIf);
    Service(sStartSrvResolverInfo.mCallback, "studio", "third-desk", 9, kOtherIf, 9631);
    Text(sStartTxtResolverInfo.mCallback, "studio", 7, kOtherIf, replacement, sizeof(replacement));
    Address(lateAddress, "new-desk", "fd00::2", 5, nullptr, 0, kOtherIf);
    VerifyOrQuit(Calls(1, 1, 1, 1, 1, 1, 1, 0) && !sBrowseInfo.mCallbackCount);
    Address(sStartIp6AddrResolverInfo.mCallback, "third-desk", "fd00::3", 4, nullptr, 0, kOtherIf);
    SuccessOrQuit(live.FromString("fd00::3"));
    VerifyOrQuit(sBrowseInfo.mCallbackCount == 1 && info.mPort == 9631);
    VerifyOrQuit(AsCoreType(&info.mHostAddress) == live && info.mHostAddressTtl == 4);
    puts("PASS  late AAAA after same-interface reconnect cannot answer for a replacement host");

    // Once all answer TTLs have elapsed, a fresh browse must ask the LAN
    // again. A goodbye followed by silence cannot return the last answer.
    AdvanceTime((kCappedTtl + 1) * 1000);
    Browse(client);
    VerifyOrQuit(Calls(1, 0, 0, 0, 0, 0, 0, 0) && sStartIf == kOtherIf);
    Found(sStartBrowserInfo.mCallback, "studio", kGone, kOtherIf);
    VerifyOrQuit(!sBrowseInfo.mCallbackCount);
    AdvanceTime(7000);
    VerifyOrQuit(Calls(1, 1, 0, 0, 0, 0, 0, 0) && sStopIf == kOtherIf);
    // An active proxy returns NOERROR with no instances on browse timeout.
    // A disabled proxy instead returns NotFound, checked above.
    VerifyOrQuit(sBrowseInfo.mCallbackCount == 1 && sBrowseInfo.mNumInstances == 0);
    SuccessOrQuit(sBrowseInfo.mError);
    VerifyOrQuit(!sBrowseInfo.mServiceInfo.mPort && !sBrowseInfo.mServiceInfo.mTxtDataSize);
    VerifyOrQuit(AsCoreType(&sBrowseInfo.mServiceInfo.mHostAddress).IsUnspecified());
    VerifyOrQuit(otBorderRoutingGetState(sInstance) == OT_BORDER_ROUTING_STATE_DISABLED);

    // A disabled manager can still have a running infrastructure link.
    // A cached index from before the discovery switch cannot stop it.
    uint32_t boundIndex;
    bool running;
    VerifyOrQuit(otPlatInfraIfStateChanged(sInstance, kInfraIfIndex, false) == OT_ERROR_INVALID_ARGS);
    SuccessOrQuit(otBorderRoutingGetInfraIfInfo(sInstance, &boundIndex, &running));
    VerifyOrQuit(boundIndex == kOtherIf && running);
    SuccessOrQuit(otBorderRoutingInit(sInstance, kInfraIfIndex, false));
    SuccessOrQuit(otBorderRoutingGetInfraIfInfo(sInstance, &boundIndex, &running));
    VerifyOrQuit(boundIndex == kInfraIfIndex && !running);
    VerifyOrQuit(otPlatInfraIfStateChanged(sInstance, kOtherIf, true) == OT_ERROR_INVALID_ARGS);
    AdvanceTime(10);
    Browse(client);
    CheckPartialAnswer(0);
    VerifyOrQuit(Calls(0, 0, 0, 0, 0, 0, 0, 0));
    SuccessOrQuit(otPlatInfraIfStateChanged(sInstance, kInfraIfIndex, true));
    AdvanceTime(10);
    Browse(client);
    VerifyOrQuit(Calls(1, 0, 0, 0, 0, 0, 0, 0) && sStartIf == kInfraIfIndex);
    SuccessOrQuit(otPlatInfraIfStateChanged(sInstance, kInfraIfIndex, false));
    AdvanceTime(10);
    VerifyOrQuit(Calls(1, 1, 0, 0, 0, 0, 0, 0) && sStopIf == kInfraIfIndex);
    puts("PASS  disabled routing manager rejects stale interface events and resumes discovery on rebind");

    FinalizeTest();
    VerifyOrQuit(sHeapAllocatedPtrs.IsEmpty());
    puts("PASS  simulated reverse discovery drops stale results across removal and interface changes");
}
