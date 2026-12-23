// Observe the first-second boundary without modifying the upstream suite.
#include <initializer_list>
#include <openthread/platform/dnssd.h>
#define otPlatDnssdUnregisterKey RecordWithdrawal
#define otPlatDnssdRegisterService RecordService
#define main upstream_proxy_main
#include "test_srp_adv_proxy.cpp"
#undef main
#undef otPlatDnssdRegisterService
#undef otPlatDnssdUnregisterKey

static unsigned registeredAt, hostKeys, serviceKeys;

void otPlatDnssdRegisterService(otInstance *instance, const otPlatDnssdService *service,
                                otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    VerifyOrQuit(!registeredAt && service->mPort == 777);
    VerifyOrQuit(StringMatch(service->mServiceInstance, "service1") && StringMatch(service->mHostName, kHostName));
    registeredAt = sNow;
    RecordService(instance, service, id, callback);
}

void otPlatDnssdUnregisterKey(otInstance *instance, const otPlatDnssdKey *key,
                              otPlatDnssdRequestId id, otPlatDnssdRegisterCallback callback)
{
    if (key->mServiceType) {
        VerifyOrQuit(StringMatch(key->mName, "service1") && StringMatch(key->mServiceType, "_srv1._udp"));
        serviceKeys++;
    } else {
        VerifyOrQuit(StringMatch(key->mName, kHostName));
        hostKeys++;
    }
    RecordWithdrawal(instance, key, id, callback);
}

static void RacePendingName(Srp::Server &server)
{
    Ip6::Udp::Socket peer(*sInstance, HandleRawAdvProxyClientUdpReceive, nullptr);
    SuccessOrQuit(peer.Open(Ip6::kNetifThreadInternal));
    SuccessOrQuit(peer.Bind());
#if OPENTHREAD_CONFIG_PLATFORM_KEY_REFERENCES_ENABLE
    RawClientKeyPair key(
        sInstance->Get<Crypto::Storage::KeyRefManager>().KeyRefFor(Crypto::Storage::KeyRefManager::kEcdsa) + 1);
#else
    RawClientKeyPair key;
#endif
    SuccessOrQuit(key.Generate());
    SendRawAdvProxySrpUpdate(peer, server.GetPort(), key, "awesomehost.default.service.arpa.",
                             "_srv1._udp.default.service.arpa.", "otherinst._srv1._udp.default.service.arpa.");
    AdvanceTime(10);
    VerifyOrQuit(server.GetResponseCounters()->mNameExists == 1);
    SendRawAdvProxySrpUpdate(peer, server.GetPort(), key, "otherhost.default.service.arpa.",
                             "_srv1._udp.default.service.arpa.", "service1._srv1._udp.default.service.arpa.");
    AdvanceTime(10);
    VerifyOrQuit(server.GetResponseCounters()->mNameExists == 2);
#if OPENTHREAD_CONFIG_PLATFORM_KEY_REFERENCES_ENABLE
    Crypto::Storage::DestroyKey(key.GetKeyRef());
#endif
    SuccessOrQuit(peer.Close());
}

int main(int argc, char **argv)
{
    bool early = argc == 2 && StringMatch(argv[1], "--early");
    bool settled = argc == 2 && StringMatch(argv[1], "--settled");
    bool retry = settled || (argc == 2 && StringMatch(argv[1], "--retry"));
    VerifyOrQuit(argc == 1 || early || retry || (argc == 2 && StringMatch(argv[1], "--baseline")));
    InitTest();
    auto &server = sInstance->Get<Srp::Server>();
    auto &client = sInstance->Get<Srp::Client>();
    auto &proxy = sInstance->Get<Srp::AdvertisingProxy>();
    Srp::Client::Service service;
    PrepareService1(service);
    NetworkData::OnMeshPrefixConfig prefix;
    prefix.Clear();
    SuccessOrQuit(AsCoreType(&prefix.mPrefix.mPrefix).FromString("fd00:cafe:beef::"));
    prefix.mPrefix.mLength = 64;
    prefix.mStable = prefix.mOnMesh = prefix.mSlaac = prefix.mPreferred = true;
    SuccessOrQuit(otBorderRouterAddOnMeshPrefix(sInstance, &prefix));
    SuccessOrQuit(otBorderRouterRegister(sInstance));
    sDnssdShouldCheckWithClient = false;
    sDnssdCallbackError = kErrorPending;
    SuccessOrQuit(otBorderRoutingInit(sInstance, kInfraIfIndex, true));
    SuccessOrQuit(server.SetAddressMode(Srp::Server::kAddressModeUnicast));
    server.SetServiceHandler(nullptr, sInstance);
    server.SetEnabled(true);
    // Exercise both the pinned setup time and a client registering
    // earlier in the server-start jitter window.
    AdvanceTime(early ? 6000 : 10000);
    VerifyOrQuit(proxy.IsRunning());
    if (retry) proxy.SetAdvTimeout(5 * 60 * 1000);
    client.SetCallback(HandleSrpClientCallback, sInstance);
    client.SetLeaseInterval(180);
    client.EnableAutoStartMode(nullptr, nullptr);
    AdvanceTime(2000);
    VerifyOrQuit(client.IsRunning() && sNow == (early ? 18000u : 22000u));
    // Let the server-start jitter request expire before adding the service.
    // Keep the client's normal random draws and all post-add deadlines.
    if (settled) AdvanceTime(10000);
    const unsigned start = sNow;
    VerifyOrQuit(client.IsRunning() && proxy.IsRunning());
    SuccessOrQuit(client.SetHostName(kHostName));
    SuccessOrQuit(client.EnableAutoHostAddress());
    SuccessOrQuit(client.AddService(service));

    // Observe the original initial deadline, then follow the same client.
    const unsigned deadline = retry ? 1200 : 1000;
    if (settled) {
        AdvanceTime(9);
        VerifyOrQuit(!registeredAt && !proxy.GetCounters().mAdvTotal && !sProcessedClientCallback);
        VerifyOrQuit(!sDnssdRegHostRequests.GetLength() && !sDnssdRegServiceRequests.GetLength() &&
                     !sDnssdRegKeyRequests.GetLength());
        for (unsigned checkpoint : {500u, 1000u, 1200u}) {
            AdvanceTime(start + checkpoint - sNow);
            VerifyOrQuit(registeredAt >= start + 10 && registeredAt <= start + 500);
            VerifyOrQuit(proxy.GetCounters().mAdvTotal == 1 && !sProcessedClientCallback);
            VerifyOrQuit(!server.GetNextHost(nullptr) && sDnssdRegHostRequests.GetLength() == 1 &&
                         sDnssdRegServiceRequests.GetLength() == 1 && sDnssdRegKeyRequests.GetLength() == 2);
        }
    } else {
        AdvanceTime(deadline);
    }
    bool late = !proxy.GetCounters().mAdvTotal;
    unsigned elapsed = deadline;
    while (!proxy.GetCounters().mAdvTotal && elapsed < 10100) {
        VerifyOrQuit(!sProcessedClientCallback && !server.GetNextHost(nullptr));
        VerifyOrQuit(!sDnssdRegHostRequests.GetLength() && !sDnssdRegServiceRequests.GetLength() &&
                     !sDnssdRegKeyRequests.GetLength());
        AdvanceTime(10);
        elapsed += 10;
    }
    VerifyOrQuit(proxy.GetCounters().mAdvTotal == 1);
    VerifyOrQuit(registeredAt >= start && registeredAt <= start + elapsed);
    VerifyOrQuit(late == (registeredAt > start + deadline));
    if (retry) {
        // Do not acknowledge anything until the same update has retried.
        // Bound from the actual first request, including its response timeout.
        while (proxy.GetCounters().mAdvTotal == 1 && sNow - registeredAt < 2500) AdvanceTime(10);
        VerifyOrQuit(sProcessedClientCallback && sLastClientCallbackError == kErrorResponseTimeout);
        VerifyOrQuit(proxy.GetCounters().mAdvTotal == 2 && !proxy.GetCounters().mAdvReplaced);
        VerifyOrQuit(!server.GetNextHost(nullptr));
        printf("retry observed by %u ms from add, %u ms from first registration\n",
               unsigned(sNow - start), unsigned(sNow - registeredAt));
        if (settled) {
            // Two draws of at most 500 ms plus the 1800 ms response timeout.
            VerifyOrQuit(sNow <= start + 2800);
            AdvanceTime(start + 3200 - sNow);
            VerifyOrQuit(proxy.GetCounters().mAdvTotal == 2 && !proxy.GetCounters().mAdvReplaced);
            VerifyOrQuit(!server.GetNextHost(nullptr));
        }
        sProcessedClientCallback = false;
    }
    const unsigned updates = retry ? 2 : 1;
    RacePendingName(server);
    VerifyOrQuit(proxy.GetCounters().mAdvTotal == updates && !sProcessedClientCallback);
    VerifyOrQuit(sDnssdRegHostRequests.GetLength() == 1 && sDnssdRegServiceRequests.GetLength() == 1 &&
                 sDnssdRegKeyRequests.GetLength() == 2);
    auto accept = [](const auto &request) {
        VerifyOrQuit(request.mCallback);
        request.mCallback(sInstance, request.mId, kErrorNone);
    };
    accept(sDnssdRegServiceRequests[0]);
    accept(sDnssdRegKeyRequests[0]);
    accept(sDnssdRegKeyRequests[1]);
    AdvanceTime(10);
    VerifyOrQuit(!sProcessedClientCallback && !server.GetNextHost(nullptr));
    accept(sDnssdRegHostRequests[0]);
    AdvanceTime(100);
    VerifyOrQuit(sProcessedClientCallback && sLastClientCallbackError == kErrorNone);
    VerifyOrQuit(service.GetState() == Srp::Client::kRegistered && proxy.GetCounters().mAdvSuccessful == updates);
    const otSrpServerHost *host = otSrpServerGetNextHost(sInstance, nullptr);
    VerifyOrQuit(host && !otSrpServerHostIsDeleted(host) && !otSrpServerGetNextHost(sInstance, host));
    VerifyOrQuit(StringMatch(otSrpServerHostGetFullName(host), "awesomehost.default.service.arpa."));
    const otSrpServerService *record = otSrpServerHostGetNextService(host, nullptr);
    VerifyOrQuit(record && !otSrpServerServiceIsDeleted(record) && otSrpServerServiceGetPort(record) == 777);
    VerifyOrQuit(StringMatch(otSrpServerServiceGetInstanceName(record), "service1._srv1._udp.default.service.arpa."));
    VerifyOrQuit(!otSrpServerHostGetNextService(host, record));

    sDnssdCallbackError = kErrorNone;
    sProcessedClientCallback = false;
    SuccessOrQuit(client.RemoveHostAndServices(true));
    AdvanceTime(15000);
    VerifyOrQuit(sProcessedClientCallback && sLastClientCallbackError == kErrorNone);
    VerifyOrQuit(!server.GetNextHost(nullptr) && proxy.IsRunning());
    VerifyOrQuit(sDnssdUnregHostRequests.GetLength() == 1 && sDnssdUnregServiceRequests.GetLength() == 1);
    // The pinned proxy withdraws the host KEY for the replaced entry and
    // for the zero-key-lease update. Check their identities independently.
    VerifyOrQuit(hostKeys == 2 && serviceKeys == 1 && sDnssdUnregKeyRequests.GetLength() == 3);
    server.SetEnabled(false);
    AdvanceTime(100);
    FinalizeTest();
    VerifyOrQuit(sHeapAllocatedPtrs.IsEmpty());
    printf("PASS  startup pending at %u ms, both conflicts rejected, registration and removal confirmed\n", registeredAt - start);
}
