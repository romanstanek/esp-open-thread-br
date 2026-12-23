// Reuse the simulated clock, radio and DNS-SD platform in the pinned OT
// unit harness. Observe the platform boundary before its synchronous ACK.
#include <openthread/platform/dnssd.h>
#define main upstream_proxy_main
#define otPlatDnssdRegisterKey RecordKey
#define otPlatDnssdUnregisterKey RecordKeyWithdrawal
#define otPlatDnssdRegisterHost RecordHostRegistration
#define otPlatDnssdUnregisterHost RecordHostWithdrawal
#define otPlatDnssdRegisterService RecordRegistration
#define otPlatDnssdUnregisterService RecordWithdrawal
#include "test_srp_adv_proxy.cpp"
#undef otPlatDnssdUnregisterService
#undef otPlatDnssdRegisterService
#undef otPlatDnssdUnregisterHost
#undef otPlatDnssdRegisterHost
#undef otPlatDnssdUnregisterKey
#undef otPlatDnssdRegisterKey
#undef main

static const char *expected;
static unsigned registrations, withdrawals;
static unsigned hostRegs, hostUnregs;
static uint16_t expectedPort;
static unsigned officeKeys, studioKeys, hostKeys;
static unsigned officeKeyUnregs, studioKeyUnregs, hostKeyUnregs;
static bool officeLive, studioLive;
static bool expireKeys, deferService;

static bool IsHostName(const char *name)
{
    return name && StringMatch(kHostName, name);
}

static bool ClientHasInstance(const char *instance)
{
    for (const Srp::Client::Service &service : sInstance->Get<Srp::Client>().GetServices()) {
        if (instance && StringMatch(instance, service.GetInstanceName())) {
            return true;
        }
    }
    return false;
}

static void CheckKeyIdentity(const otPlatDnssdKey *key, bool registered)
{
    VerifyOrQuit(key && key->mName);
    if (registered) {
        VerifyOrQuit(key->mKeyDataLength == 68);
        VerifyOrQuit(key->mTtl == 180);
    }
    if (!key->mServiceType) {
        VerifyOrQuit(IsHostName(key->mName));
        return;
    }
    VerifyOrQuit(StringMatch("_srv1._udp", key->mServiceType));
    VerifyOrQuit(StringMatch("office", key->mName) || StringMatch("studio", key->mName));
}

void otPlatDnssdRegisterKey(otInstance *instance, const otPlatDnssdKey *key,
                           otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    // A removed name keeps its KEY lease after the client drops the service.
    bool check = sDnssdShouldCheckWithClient;
    CheckKeyIdentity(key, true);
    if (!key->mServiceType) {
        hostKeys++;
    } else if (StringMatch("office", key->mName)) {
        officeKeys++;
    } else {
        studioKeys++;
    }
    if (sDnssdShouldCheckWithClient &&
        (key->mServiceType ? !ClientHasInstance(key->mName)
                           : !IsHostName(sInstance->Get<Srp::Client>().GetHostInfo().GetName()))) {
        sDnssdShouldCheckWithClient = false;
    }
    RecordKey(instance, key, id, callback);
    sDnssdShouldCheckWithClient = check;
}

void otPlatDnssdUnregisterKey(otInstance *instance, const otPlatDnssdKey *key,
                             otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    bool check = sDnssdShouldCheckWithClient;
    CheckKeyIdentity(key, false);
    if (!key->mServiceType) {
        hostKeyUnregs++;
    } else if (StringMatch("office", key->mName)) {
        officeKeyUnregs++;
    } else {
        studioKeyUnregs++;
    }
    if (sDnssdShouldCheckWithClient &&
        (key->mServiceType ? !ClientHasInstance(key->mName)
                           : !IsHostName(sInstance->Get<Srp::Client>().GetHostInfo().GetName()))) {
        sDnssdShouldCheckWithClient = false;
    }
    RecordKeyWithdrawal(instance, key, id, callback);
    sDnssdShouldCheckWithClient = check;
}

void otPlatDnssdRegisterHost(otInstance *instance, const otPlatDnssdHost *host,
                            otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    VerifyOrQuit(host && IsHostName(host->mHostName));
    VerifyOrQuit(host->mAddressesLength >= 1);
    VerifyOrQuit(host->mTtl == 180);
    hostRegs++;
    RecordHostRegistration(instance, host, id, callback);
}

void otPlatDnssdUnregisterHost(otInstance *instance, const otPlatDnssdHost *host,
                              otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    VerifyOrQuit(host && IsHostName(host->mHostName));
    hostUnregs++;
    RecordHostWithdrawal(instance, host, id, callback);
}

void otPlatDnssdRegisterService(otInstance *instance, const otPlatDnssdService *service,
                               otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    VerifyOrQuit(service && expected && StringMatch(expected, service->mServiceInstance));
    VerifyOrQuit(IsHostName(service->mHostName));
    VerifyOrQuit(StringMatch("_srv1._udp", service->mServiceType));
    VerifyOrQuit(service->mPort == expectedPort);
    VerifyOrQuit(service->mTtl == 180);
    VerifyOrQuit(!officeLive && !studioLive);
    if (StringMatch("office", service->mServiceInstance)) {
        officeLive = true;
    } else {
        VerifyOrQuit(StringMatch("studio", service->mServiceInstance));
        studioLive = true;
    }
    registrations++;
    const auto saved = sDnssdCallbackError;
    if (deferService) sDnssdCallbackError = kErrorPending;
    RecordRegistration(instance, service, id, callback);
    sDnssdCallbackError = saved;
}

void otPlatDnssdUnregisterService(otInstance *instance, const otPlatDnssdService *service,
                                 otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    VerifyOrQuit(service && expected && StringMatch(expected, service->mServiceInstance));
    VerifyOrQuit(IsHostName(service->mHostName));
    VerifyOrQuit(StringMatch("_srv1._udp", service->mServiceType));
    if (StringMatch("office", service->mServiceInstance)) {
        VerifyOrQuit(officeLive && !studioLive);
        officeLive = false;
    } else {
        VerifyOrQuit(StringMatch("studio", service->mServiceInstance));
        VerifyOrQuit(studioLive && !officeLive);
        studioLive = false;
    }
    withdrawals++;
    RecordWithdrawal(instance, service, id, callback);
}

static void Check(unsigned adds, unsigned removes)
{
    VerifyOrQuit(registrations == adds && withdrawals == removes);
}

static void CheckLive(bool office, bool studio)
{
    VerifyOrQuit(officeLive == office && studioLive == studio);
}

static void CheckKeys(unsigned office, unsigned studio, unsigned host,
                      unsigned officeGone, unsigned studioGone, unsigned hostGone)
{
    VerifyOrQuit(officeKeys == office && studioKeys == studio && hostKeys == host);
    VerifyOrQuit(officeKeyUnregs == officeGone && studioKeyUnregs == studioGone &&
                 hostKeyUnregs == hostGone);
}

static const otSrpServerHost *FindHost(void)
{
    const otSrpServerHost *host = otSrpServerGetNextHost(sInstance, nullptr);
    const char *full;

    VerifyOrQuit(host && !otSrpServerGetNextHost(sInstance, host));
    full = otSrpServerHostGetFullName(host);
    VerifyOrQuit(full && strncmp(full, kHostName, strlen(kHostName)) == 0 &&
                 full[strlen(kHostName)] == '.');
    return host;
}

static const otSrpServerService *FindService(const otSrpServerHost *host, const char *label)
{
    const otSrpServerService *service;

    for (service = otSrpServerHostGetNextService(host, nullptr); service;
         service = otSrpServerHostGetNextService(host, service)) {
        if (StringMatch(label, otSrpServerServiceGetInstanceLabel(service))) {
            VerifyOrQuit(otSrpServerServiceMatchesServiceName(service, "_srv1._udp.default.service.arpa."));
            return service;
        }
    }
    return nullptr;
}

static void CheckLeaseBounds(const otSrpServerHost *host, bool live)
{
    otSrpServerLeaseInfo lease;
    otSrpServerLeaseConfig config;

    otSrpServerGetLeaseConfig(sInstance, &config);
    otSrpServerHostGetLeaseInfo(host, &lease);
    VerifyOrQuit(config.mMaxKeyLease == (expireKeys ? 900u : 189u * 3600u));
    VerifyOrQuit(lease.mKeyLease == config.mMaxKeyLease * 1000u);
    VerifyOrQuit(lease.mRemainingKeyLease > lease.mRemainingLease);
    if (live) {
        VerifyOrQuit(lease.mLease == 180000);
        VerifyOrQuit(lease.mRemainingLease > 1 && lease.mRemainingLease <= 180000);
    } else {
        VerifyOrQuit(otSrpServerHostIsDeleted(host));
        VerifyOrQuit(lease.mRemainingLease == 0);
        VerifyOrQuit(lease.mRemainingKeyLease > 1);
    }
}

static void SetPlatform(otPlatDnssdState state)
{
    sDnssdState = state;
    otPlatDnssdStateHandleStateChange(sInstance);
    AdvanceTime(5);
    VerifyOrQuit(sInstance->Get<Srp::AdvertisingProxy>().IsRunning() == (state == OT_PLAT_DNSSD_READY));
    if (state == OT_PLAT_DNSSD_STOPPED) {
        // Platform shutdown discards records without unregister callbacks.
        officeLive = studioLive = false;
    }
}

int main(int argc, char **argv)
{
    expireKeys = argc == 2 && StringMatch(argv[1], "--expire-keys");
    VerifyOrQuit(argc == 1 || expireKeys);
    InitTest();
    auto &server = sInstance->Get<Srp::Server>();
    auto &client = sInstance->Get<Srp::Client>();
    auto &proxy = sInstance->Get<Srp::AdvertisingProxy>();
    NetworkData::OnMeshPrefixConfig prefix;
    const otSrpServerHost *host;
    const otSrpServerService *office;
    const otSrpServerService *studio;
    otSrpServerLeaseInfo lease;
    unsigned hostUnregsBeforeExpiry;

    prefix.Clear();
    SuccessOrQuit(AsCoreType(&prefix.mPrefix.mPrefix).FromString("fd00:cafe:beef::"));
    prefix.mPrefix.mLength = 64;
    prefix.mStable = prefix.mOnMesh = prefix.mSlaac = prefix.mPreferred = true;
    SuccessOrQuit(otBorderRouterAddOnMeshPrefix(sInstance, &prefix));
    SuccessOrQuit(otBorderRouterRegister(sInstance));
    sDnssdCallbackError = kErrorNone;
    SuccessOrQuit(server.SetAddressMode(Srp::Server::kAddressModeUnicast));
    if (expireKeys) {
        // Keep the simulated time bounded while preserving the 180 s service lease.
        otSrpServerLeaseConfig config = {180, 180, 900, 900};
        SuccessOrQuit(otSrpServerSetLeaseConfig(sInstance, &config));
    }
    server.SetEnabled(true);
    AdvanceTime(10000);
    VerifyOrQuit(server.GetState() == Srp::Server::kStateRunning);
    VerifyOrQuit(!proxy.IsRunning());
    // The manual lab starts SRP before making the infrastructure link
    // available. Neither proxy needs automatic routing to be enabled.
    SuccessOrQuit(otBorderRoutingInit(sInstance, kInfraIfIndex, false));
    VerifyOrQuit(!proxy.IsRunning());
    SuccessOrQuit(otPlatInfraIfStateChanged(sInstance, kInfraIfIndex, true));
    AdvanceTime(10);
    VerifyOrQuit(otBorderRoutingGetState(sInstance) == OT_BORDER_ROUTING_STATE_DISABLED);
    VerifyOrQuit(proxy.IsRunning());
    client.SetCallback(HandleSrpClientCallback, sInstance);
    client.SetLeaseInterval(180);
    VerifyOrQuit(client.GetLeaseInterval() == 180);
    VerifyOrQuit(client.GetKeyLeaseInterval() == 14u * 24u * 3600u);
    client.EnableAutoStartMode(nullptr, nullptr);
    AdvanceTime(2000);
    VerifyOrQuit(client.IsRunning());
    SuccessOrQuit(client.SetHostName(kHostName));
    SuccessOrQuit(client.EnableAutoHostAddress());

    Srp::Client::Service service;
    PrepareService1(service);
    expected = "office";
    expectedPort = 777;
    service.mInstanceName = expected;
    SuccessOrQuit(client.AddService(service));
    AdvanceTime(15000);
    VerifyOrQuit(service.GetState() == Srp::Client::kRegistered);
    Check(1, 0);
    CheckLive(true, false);
    VerifyOrQuit(hostRegs == 1 && hostUnregs == 0);
    CheckKeys(1, 0, 1, 0, 0, 0);
    host = FindHost();
    VerifyOrQuit(!otSrpServerHostIsDeleted(host));
    office = FindService(host, "office");
    VerifyOrQuit(office && !otSrpServerServiceIsDeleted(office));
    VerifyOrQuit(otSrpServerServiceGetPort(office) == 777);
    CheckLeaseBounds(host, true);

    // Rename is a withdrawal followed by a new instance under the same host.
    SuccessOrQuit(client.RemoveService(service));
    AdvanceTime(15000);
    VerifyOrQuit(service.GetState() == Srp::Client::kRemoved);
    Check(1, 1);
    CheckLive(false, false);
    CheckKeys(1, 0, 1, 0, 0, 0);
    host = FindHost();
    office = FindService(host, "office");
    VerifyOrQuit(office && otSrpServerServiceIsDeleted(office));
    otSrpServerServiceGetLeaseInfo(office, &lease);
    VerifyOrQuit(lease.mRemainingLease == 0 && lease.mRemainingKeyLease > 1);

    PrepareService1(service);
    expected = "studio";
    expectedPort = 778;
    service.mInstanceName = expected;
    service.mPort = expectedPort;
    SuccessOrQuit(client.AddService(service));
    AdvanceTime(15000);
    VerifyOrQuit(service.GetState() == Srp::Client::kRegistered);
    Check(2, 1);
    CheckLive(false, true);
    CheckKeys(1, 1, 1, 0, 0, 0);
    host = FindHost();
    office = FindService(host, "office");
    studio = FindService(host, "studio");
    VerifyOrQuit(office && otSrpServerServiceIsDeleted(office));
    VerifyOrQuit(studio && !otSrpServerServiceIsDeleted(studio));
    VerifyOrQuit(otSrpServerServiceGetPort(studio) == 778);
    CheckLeaseBounds(host, true);

    // Platform restart drops its local records. Restore only the current name.
    SetPlatform(OT_PLAT_DNSSD_STOPPED);
    Check(2, 1);
    CheckLive(false, false);
    // Hold only the service acknowledgments across a second outage.
    // A late conflict from the old request must not poison the new one.
    deferService = true;
    SetPlatform(OT_PLAT_DNSSD_READY);
    Check(3, 1);
    CheckLive(false, true);
    const auto old = sDnssdRegServiceRequests[2];
    SetPlatform(OT_PLAT_DNSSD_STOPPED);
    CheckLive(false, false);
    SetPlatform(OT_PLAT_DNSSD_READY);
    deferService = false;
    Check(4, 1);
    const auto fresh = sDnssdRegServiceRequests[3];
    VerifyOrQuit(old.mCallback && fresh.mCallback && old.mId != fresh.mId);
    old.mCallback(sInstance, old.mId, kErrorDuplicated);
    AdvanceTime(5);
    Check(4, 1);
    CheckLive(false, true);
    fresh.mCallback(sInstance, fresh.mId, kErrorNone);
    AdvanceTime(5);
    VerifyOrQuit(hostRegs == 3 && hostUnregs == 0);
    CheckKeys(3, 3, 3, 0, 0, 0);
    sProcessedClientCallback = false;
    AdvanceTime(181000);
    VerifyOrQuit(sProcessedClientCallback && sLastClientCallbackError == kErrorNone);
    VerifyOrQuit(service.GetState() == Srp::Client::kRegistered);
    Check(4, 1);
    CheckLive(false, true);
    CheckKeys(3, 3, 3, 0, 0, 0);
    host = FindHost();
    studio = FindService(host, "studio");
    VerifyOrQuit(!otSrpServerHostIsDeleted(host));
    VerifyOrQuit(studio && !otSrpServerServiceIsDeleted(studio));
    VerifyOrQuit(otSrpServerServiceGetPort(studio) == 778);
    CheckLeaseBounds(host, true);

    // Silent client loss must produce a withdrawal without an SRP delete.
    client.ClearHostAndServices();
    sDnssdShouldCheckWithClient = false;
    host = FindHost();
    VerifyOrQuit(!otSrpServerHostIsDeleted(host));
    otSrpServerHostGetLeaseInfo(host, &lease);
    CheckLeaseBounds(host, true);
    hostUnregsBeforeExpiry = hostUnregs;
    AdvanceTime(lease.mRemainingLease - 1);
    Check(4, 1);
    CheckLive(false, true);
    host = FindHost();
    studio = FindService(host, "studio");
    VerifyOrQuit(!otSrpServerHostIsDeleted(host));
    VerifyOrQuit(studio && !otSrpServerServiceIsDeleted(studio));
    CheckKeys(3, 3, 3, 0, 0, 0);
    AdvanceTime(2);
    Check(4, 2);
    CheckLive(false, false);
    VerifyOrQuit(hostUnregs == hostUnregsBeforeExpiry + 1);
    VerifyOrQuit(sDnssdUnregHostRequests.GetLength() == hostUnregs);
    CheckKeys(3, 3, 3, 0, 0, 0);
    host = FindHost();
    office = FindService(host, "office");
    studio = FindService(host, "studio");
    VerifyOrQuit(office && otSrpServerServiceIsDeleted(office));
    VerifyOrQuit(studio && otSrpServerServiceIsDeleted(studio));
    CheckLeaseBounds(host, false);

    // A second platform restart may restore retained keys, never expired services.
    SetPlatform(OT_PLAT_DNSSD_STOPPED);
    SetPlatform(OT_PLAT_DNSSD_READY);
    Check(4, 2);
    CheckLive(false, false);
    VerifyOrQuit(hostRegs == 3);
    CheckKeys(4, 4, 4, 0, 0, 0);
    AdvanceTime(181000);
    Check(4, 2);
    CheckLive(false, false);
    CheckKeys(4, 4, 4, 0, 0, 0);
    host = FindHost();
    CheckLeaseBounds(host, false);
    if (expireKeys) {
        // A silent client must eventually release both names without a
        // server shutdown. The old instance has its own earlier deadline.
        office = FindService(host, "office");
        VerifyOrQuit(office);
        otSrpServerServiceGetLeaseInfo(office, &lease);
        VerifyOrQuit(lease.mRemainingKeyLease > 1);
        AdvanceTime(lease.mRemainingKeyLease - 1);
        CheckKeys(4, 4, 4, 0, 0, 0);
        AdvanceTime(2);
        CheckKeys(4, 4, 4, 1, 0, 0);
        host = FindHost();
        VerifyOrQuit(!FindService(host, "office") && FindService(host, "studio"));
        otSrpServerHostGetLeaseInfo(host, &lease);
        VerifyOrQuit(lease.mRemainingKeyLease > 1);
        AdvanceTime(lease.mRemainingKeyLease - 1);
        CheckKeys(4, 4, 4, 1, 0, 0);
        AdvanceTime(2);
        VerifyOrQuit(!otSrpServerGetNextHost(sInstance, nullptr));
        VerifyOrQuit(proxy.IsRunning());
        CheckKeys(4, 4, 4, 1, 1, 1);
    }
    server.SetEnabled(false);
    AdvanceTime(100);
    Check(4, 2);
    CheckLive(false, false);
    CheckKeys(4, 4, 4, 1, 1, 1);
    VerifyOrQuit(!proxy.IsRunning());
    FinalizeTest();
    VerifyOrQuit(sHeapAllocatedPtrs.IsEmpty());
    puts("PASS  late service conflict across two reconnects leaves the renewed registration intact");
    if (expireKeys)
        puts("PASS  simulated retained keys expire while the SRP server stays running");
    else
        puts("PASS  simulated SRP rename, reconnect, renewal and silent lease expiry");
}
