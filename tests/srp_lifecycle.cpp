// Reuse the simulated clock, radio and DNS-SD platform in the pinned OT
// unit harness. Observe the platform boundary before its synchronous ACK.
#include <openthread/platform/dnssd.h>
#define main upstream_proxy_main
#define otPlatDnssdRegisterKey RecordKey
#define otPlatDnssdRegisterService RecordRegistration
#define otPlatDnssdUnregisterService RecordWithdrawal
#include "test_srp_adv_proxy.cpp"
#undef otPlatDnssdUnregisterService
#undef otPlatDnssdRegisterService
#undef main
#undef otPlatDnssdRegisterKey

static const char *expected;
static unsigned registrations, withdrawals;
static uint16_t expectedPort;
static unsigned officeKeys;

void otPlatDnssdRegisterKey(otInstance *instance, const otPlatDnssdKey *key,
                           otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    // An SRP delete retains the name's KEY lease. On reconnect that key
    // has no live client service to compare against, unlike the new SRV.
    bool check = sDnssdShouldCheckWithClient;
    if (key->mServiceType && StringMatch("office", key->mName)) {
        VerifyOrQuit(StringMatch("_srv1._udp", key->mServiceType));
        officeKeys++;
        if (withdrawals) sDnssdShouldCheckWithClient = false;
    }
    RecordKey(instance, key, id, callback);
    sDnssdShouldCheckWithClient = check;
}

void otPlatDnssdRegisterService(otInstance *instance, const otPlatDnssdService *service,
                               otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    VerifyOrQuit(expected && StringMatch(expected, service->mServiceInstance));
    VerifyOrQuit(StringMatch("_srv1._udp", service->mServiceType));
    VerifyOrQuit(service->mPort == expectedPort);
    registrations++;
    RecordRegistration(instance, service, id, callback);
}

void otPlatDnssdUnregisterService(otInstance *instance, const otPlatDnssdService *service,
                                 otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    VerifyOrQuit(expected && StringMatch(expected, service->mServiceInstance));
    VerifyOrQuit(StringMatch("_srv1._udp", service->mServiceType));
    withdrawals++;
    RecordWithdrawal(instance, service, id, callback);
}

static void Check(unsigned adds, unsigned removes)
{
    VerifyOrQuit(registrations == adds && withdrawals == removes);
}

static void SetPlatform(otPlatDnssdState state)
{
    sDnssdState = state;
    otPlatDnssdStateHandleStateChange(sInstance);
    AdvanceTime(5);
    VerifyOrQuit(sInstance->Get<Srp::AdvertisingProxy>().IsRunning() == (state == OT_PLAT_DNSSD_READY));
}

int main()
{
    InitTest();
    auto &server = sInstance->Get<Srp::Server>();
    auto &client = sInstance->Get<Srp::Client>();
    auto &proxy = sInstance->Get<Srp::AdvertisingProxy>();
    NetworkData::OnMeshPrefixConfig prefix;
    prefix.Clear();
    SuccessOrQuit(AsCoreType(&prefix.mPrefix.mPrefix).FromString("fd00:cafe:beef::"));
    prefix.mPrefix.mLength = 64;
    prefix.mStable = prefix.mOnMesh = prefix.mSlaac = prefix.mPreferred = true;
    SuccessOrQuit(otBorderRouterAddOnMeshPrefix(sInstance, &prefix));
    SuccessOrQuit(otBorderRouterRegister(sInstance));
    sDnssdCallbackError = kErrorNone;
    SuccessOrQuit(otBorderRoutingInit(sInstance, kInfraIfIndex, true));
    SuccessOrQuit(server.SetAddressMode(Srp::Server::kAddressModeUnicast));
    server.SetEnabled(true);
    AdvanceTime(10000);
    VerifyOrQuit(proxy.IsRunning());
    client.SetCallback(HandleSrpClientCallback, sInstance);
    client.SetLeaseInterval(180);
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

    // Rename is a withdrawal followed by a new instance under the same host.
    SuccessOrQuit(client.RemoveService(service));
    AdvanceTime(15000);
    VerifyOrQuit(service.GetState() == Srp::Client::kRemoved);
    Check(1, 1);
    PrepareService1(service);
    expected = "studio";
    expectedPort = 778;
    service.mInstanceName = expected;
    service.mPort = expectedPort;
    SuccessOrQuit(client.AddService(service));
    AdvanceTime(15000);
    VerifyOrQuit(service.GetState() == Srp::Client::kRegistered);
    Check(2, 1);

    // Platform restart drops its local records. Restore only the current name.
    VerifyOrQuit(officeKeys == 1);
    SetPlatform(OT_PLAT_DNSSD_STOPPED);
    Check(2, 1);
    SetPlatform(OT_PLAT_DNSSD_READY);
    Check(3, 1);
    VerifyOrQuit(officeKeys == 2);
    sProcessedClientCallback = false;
    AdvanceTime(181000);
    VerifyOrQuit(sProcessedClientCallback && sLastClientCallbackError == kErrorNone);
    Check(3, 1);

    // Silent client loss must produce a withdrawal without an SRP delete.
    client.ClearHostAndServices();
    sDnssdShouldCheckWithClient = false;
    const otSrpServerHost *host = otSrpServerGetNextHost(sInstance, nullptr);
    VerifyOrQuit(host && !otSrpServerHostIsDeleted(host));
    otSrpServerLeaseInfo lease;
    otSrpServerHostGetLeaseInfo(host, &lease);
    VerifyOrQuit(lease.mRemainingLease > 1 && lease.mRemainingLease <= 180000);
    AdvanceTime(lease.mRemainingLease - 1);
    Check(3, 1);
    AdvanceTime(2);
    Check(3, 2);
    VerifyOrQuit(sDnssdUnregHostRequests.GetLength() == 1);
    // A second platform restart may restore retained keys, never expired services.
    SetPlatform(OT_PLAT_DNSSD_STOPPED);
    SetPlatform(OT_PLAT_DNSSD_READY);
    Check(3, 2);
    AdvanceTime(181000);
    Check(3, 2);
    server.SetEnabled(false);
    AdvanceTime(100);
    Check(3, 2);
    FinalizeTest();
    VerifyOrQuit(sHeapAllocatedPtrs.IsEmpty());
    puts("PASS  simulated SRP rename, reconnect, renewal and silent lease expiry");
}
