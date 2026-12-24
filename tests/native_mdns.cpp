// Reuse the pinned SRP radio and clock. Only the Ethernet socket is simulated.
#define main upstream_srp_main
#include "test_srp_server.cpp"
#undef main
#include <openthread/border_routing.h>
#include <openthread/mdns.h>
#include <openthread/netdata_publisher.h>
#include <openthread/platform/infra_if.h>
extern "C" {
#include "discovery_follow.h"
#include "srp.h"
#include "srp_mdns.h"
}

using namespace ot;
static constexpr uint32_t kLan = 7;
static const char *stage;
static bool listening, trial;
static const uint8_t local[16] = {0xfe, 0x80, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1};
static uint8_t queued[32][LAB_MDNS_MAX_MESSAGE];
static uint16_t sizes[32];
static unsigned count;

// Let Router Solicitation finish on the otherwise empty simulated LAN.
// Preserve the upstream failing transmit stub for the original controls.
static bool acceptNd;
extern "C" otError otPlatInfraIfSendIcmp6Nd(otInstance *, uint32_t index, const otIp6Address *,
                                          const uint8_t *, uint16_t)
{
    return acceptNd && index == kLan ? OT_ERROR_NONE : OT_ERROR_FAILED;
}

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

static bool rejectProbe, checkProbeOrder;
static unsigned probes, responses;

static bool Send(const uint8_t *dst, uint16_t port, uint32_t index, const uint8_t *data, uint16_t length)
{
    VerifyOrQuit(listening && index == kLan && port == LAB_MDNS_PORT);
    VerifyOrQuit(stage && dst[0] == 0xff && dst[1] == 2 && dst[15] == 0xfb);
    VerifyOrQuit(count < 32 && length <= LAB_MDNS_MAX_MESSAGE);
    VerifyOrQuit(length >= 12);
    if (data[2] & 0x80) {
        if (checkProbeOrder) VerifyOrQuit(probes >= 3);
        responses++;
    } else if (data[8] || data[9]) {
        probes++;
        if (rejectProbe) return false;
    }
    memcpy(queued[count], data, length);
    sizes[count++] = length;
    if (trial) printf("FRAME %u router ", unsigned(otPlatAlarmMilliGetNow()));
    else printf("WIRE %s ", stage);
    for (uint16_t i = 0; i < length; i++) printf("%02x", data[i]);
    putchar('\n');
    return true;
}

// Deliver local multicast loopback on a later poll, outside the TX callback.
static void Poll(unsigned ms)
{
    VerifyOrQuit(ms % 100 == 0);
    for (; ms; ms -= 100) {
        AdvanceTime(100);
        for (unsigned i = 0; i < count; i++)
            lab_srp_mdns_rx(sInstance, kLan, local, LAB_MDNS_PORT, false, queued[i], sizes[i]);
        count = 0;
    }
    VerifyOrQuit(otBorderRoutingGetState(sInstance) == OT_BORDER_ROUTING_STATE_RUNNING);
}

static void Start(void)
{
    VerifyOrQuit(lab_srp_mdns_start(sInstance) && listening);
    lab_srp_mdns_addresses(sInstance, kLan, &local, 1);
    Poll(10000);
    VerifyOrQuit(sInstance->Get<Srp::AdvertisingProxy>().IsRunning());
}

static void Mark(const char *action)
{
    stage = action;
    printf("MARK %u %s\n", unsigned(otPlatAlarmMilliGetNow()), action);
}

static void Register(Srp::Client &client, Srp::Client::Service &service, unsigned version, unsigned settleMs = 15000)
{
    static const uint8_t versions[] = {'1', '2', '3', '4'};
    static otDnsTxtEntry txt;
    txt = {"v", versions + version - 1, 1};
    memset(&service, 0, sizeof(service));
    service.mInstanceName = version <= 2 ? "bench" : version == 3 ? "studio" : "control";
    service.mName = "_demo._udp";
    service.mPort = 12344 + version;
    service.mTxtEntries = &txt;
    service.mNumTxtEntries = 1;
    SuccessOrQuit(client.AddService(service));
    Poll(settleMs);
    VerifyOrQuit(service.GetState() == Srp::Client::kRegistered);
}

static void Browse()
{
    const uint8_t query[] = {0,0,0,0,0,1,0,0,0,0,0,0,
        5,'_','d','e','m','o',4,'_','u','d','p',5,'l','o','c','a','l',0,0,12,0,1};
    uint8_t peer[16];
    memcpy(peer, local, sizeof(peer));
    peer[15] = 2;
    if (trial) {
        printf("FRAME %u browser ", unsigned(otPlatAlarmMilliGetNow()));
        for (uint8_t byte : query) printf("%02x", byte);
        putchar('\n');
    }
    if (listening) lab_srp_mdns_rx(sInstance, kLan, peer, LAB_MDNS_PORT, false, query, sizeof(query));
}

static void SampleStudioLease(void)
{
    const auto *host = otSrpServerGetNextHost(sInstance, nullptr);
    VerifyOrQuit(host && !strcmp(otSrpServerHostGetFullName(host), "lab-node.default.service.arpa."));
    // The earlier bench registration can still have a retained key.
    const otSrpServerService *studio = nullptr;
    for (const auto *entry = otSrpServerHostGetNextService(host, nullptr); entry;
         entry = otSrpServerHostGetNextService(host, entry)) {
        if (otSrpServerServiceMatchesInstanceName(entry, "studio._demo._udp.default.service.arpa.")) {
            VerifyOrQuit(!studio);
            studio = entry;
        }
    }
    VerifyOrQuit(studio);
    unsigned now = otPlatAlarmMilliGetNow();
    if (otSrpServerServiceIsDeleted(studio)) {
        printf("LEASE %u deleted\n", now);
    } else {
        otSrpServerLeaseInfo info{};
        otSrpServerServiceGetLeaseInfo(studio, &info);
        VerifyOrQuit(otSrpServerServiceGetPort(studio) == 12347 && info.mLease == 180000 &&
                     info.mRemainingLease <= info.mLease);
        printf("LEASE %u %u\n", now, unsigned(info.mRemainingLease));
    }
}

static void RunTrial(Srp::Client &client, Srp::Client::Service &service)
{
    Mark("off");
    Browse();
    Poll(11000);
    Mark("on");
    Start();
    Browse();
    Poll(3000);
    Mark("update");
    SuccessOrQuit(client.ClearService(service));
    Register(client, service, 2);
    Browse();
    Poll(3000);
    Mark("remove");
    SuccessOrQuit(client.RemoveService(service));
    Poll(15000);
    VerifyOrQuit(service.GetState() == Srp::Client::kRemoved);
    Mark("rename");
    Register(client, service, 3, 5000);
    SampleStudioLease();
    Poll(10000);
    SampleStudioLease();
    Browse();
    for (unsigned i = 0; i < 19; i++) {
        Poll(10000);
        SampleStudioLease();
    }
    VerifyOrQuit(service.GetState() == Srp::Client::kRegistered);
    Browse();
    Poll(3000);
    Mark("clear");
    client.ClearHostAndServices();
    Poll(100);
    SampleStudioLease();
    for (unsigned i = 0; i < 199; i++) {
        Poll(1000);
        SampleStudioLease();
    }
    Poll(900);
    const auto *host = otSrpServerGetNextHost(sInstance, nullptr);
    VerifyOrQuit(host && otSrpServerHostIsDeleted(host));
    Browse();
    Poll(5000);
    Mark("control");
    SuccessOrQuit(client.SetHostName("lab-check"));
    SuccessOrQuit(client.EnableAutoHostAddress());
    Register(client, service, 4);
    Browse();
    Poll(3000);
    Mark("cleanup");
    SuccessOrQuit(client.RemoveHostAndServices(true));
    Poll(15000);
    auto stats = lab_srp_mdns_stats();
    VerifyOrQuit(!stats.tx_dropped && !stats.rx_dropped && !stats.open_failed);
}

// Advance the pinned test clock one tasklet batch at a time. AdvanceTime()
// drains every posted batch, including the one committing the SRP update.
static void PendingUpdate(Srp::Client &client, Srp::Client::Service &service)
{
    static const uint8_t value = '2';
    static const otDnsTxtEntry txt = {"v", &value, 1};
    stage = "update";
    SuccessOrQuit(client.ClearService(service)); // local only, no deregistration
    service.mLease = 0; // Discard the previous update flag and request the client default.
    service.mPort = 888;
    service.mTxtEntries = &txt;
    service.mNumTxtEntries = 1;
    auto &proxy = sInstance->Get<Srp::AdvertisingProxy>();
    auto before = proxy.GetCounters();
    SuccessOrQuit(client.AddService(service));
    unsigned start = sNow;
    for (unsigned i = 0; i < 1000 && proxy.GetCounters().mAdvTotal == before.mAdvTotal; ++i) {
        if (sRadioTxOngoing) {
            sRadioTxOngoing = false;
            otPlatRadioTxStarted(sInstance, &sRadioTxFrame);
            otPlatRadioTxDone(sInstance, &sRadioTxFrame, nullptr, OT_ERROR_NONE);
        }
        if (otTaskletsArePending(sInstance)) {
            otTaskletsProcess(sInstance);
        } else {
            VerifyOrQuit(sAlarmOn && sAlarmTime - start <= 15000);
            sNow = sAlarmTime;
            otPlatAlarmMilliFired(sInstance);
        }
    }
    VerifyOrQuit(service.GetState() == Srp::Client::kAdding &&
                 proxy.GetCounters().mAdvTotal == before.mAdvTotal + 1 &&
                 proxy.GetCounters().mAdvSuccessful == before.mAdvSuccessful);
}

static Ip6::Prefix FavoredOmr()
{
    Ip6::Prefix prefix;
    otRoutePreference pref;
    SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(sInstance, &prefix, &pref));
    VerifyOrQuit(prefix.GetLength() == 64);
    return prefix;
}

static Ip6::Address Slaac(const Ip6::Prefix &prefix, bool preferred)
{
    Ip6::Address result;
    bool found = false;
    for (auto *ip = otIp6GetUnicastAddresses(sInstance); ip; ip = ip->mNext) {
        if (!AsCoreType(&ip->mAddress).MatchesPrefix(prefix)) continue;
        VerifyOrQuit(!found && ip->mValid && ip->mPreferred == preferred &&
                     ip->mAddressOrigin == OT_ADDRESS_ORIGIN_SLAAC);
        found = true;
        result = AsCoreType(&ip->mAddress);
    }
    VerifyOrQuit(found);
    return result;
}

static void RunFollow(Srp::Client &client, Srp::Client::Service &service, bool pending, bool renumber)
{
    // Session and epoch numbers stand in for the worker. The renumber
    // case changes the manager's OMR while the update is in the proxy.
    lab_follow follow{};
    lab_follow_arm(&follow, 1, kLan, 1);
    auto &proxy = sInstance->Get<Srp::AdvertisingProxy>();
    auto before = proxy.GetCounters();
    if (pending) PendingUpdate(client, service);
    else {
        client.DisableAutoStartMode();
        client.Stop();
        client.ClearHostAndServices(); // no deregistration or automatic replay
    }
    auto *host = otSrpServerGetNextHost(sInstance, nullptr);
    VerifyOrQuit(host && !otSrpServerHostIsDeleted(host));
    auto *entry = otSrpServerHostGetNextService(host, nullptr);
    VerifyOrQuit(entry && !otSrpServerServiceIsDeleted(entry) && otSrpServerServiceGetPort(entry) == 777);
    Ip6::Prefix previous, next, link;
    Ip6::Address oldAddress, nextAddress;
    if (renumber) {
        previous = FavoredOmr();
        oldAddress = Slaac(previous, true);
        SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(sInstance, &link));
        VerifyOrQuit(link.GetLength() == 64);
        next = previous;
        next.mPrefix.mFields.m8[7] ^= 0x40;
        SuccessOrQuit(otBorderRoutingSetOmrConfig(sInstance, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM,
                                                 &next, OT_ROUTE_PREFERENCE_MED));
        VerifyOrQuit(next != link && FavoredOmr() == next && service.GetState() == Srp::Client::kAdding);
    }
    auto now = otPlatAlarmMilliGetNow();
    VerifyOrQuit(lab_follow_step(&follow, now, 1, kLan, 2, true, true,
                 lab_srp_owned(sInstance) && lab_srp_mdns_active(sInstance), false) == LAB_FOLLOW_WITHDRAW);
    stage = "empty";
    lab_srp_stop(sInstance);
    if (pending) VerifyOrQuit(proxy.GetCounters().mAdvRejected == before.mAdvRejected + 1);
    VerifyOrQuit(!listening && !sInstance->Get<Srp::AdvertisingProxy>().IsRunning());
    VerifyOrQuit(otSrpServerGetState(sInstance) == OT_SRP_SERVER_STATE_DISABLED &&
                 !otSrpServerGetNextHost(sInstance, nullptr));
    for (unsigned elapsed = 100; elapsed <= 3000; elapsed += 100) {
        Poll(100);
        if (renumber) {
            Ip6::Prefix current;
            SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(sInstance, &current));
            VerifyOrQuit(current == link && FavoredOmr() == next);
        }
        VerifyOrQuit(!listening && !client.IsRunning() && !otSrpServerGetNextHost(sInstance, nullptr));
        bool idle = lab_srp_idle(sInstance) && lab_srp_mdns_idle(sInstance);
        VerifyOrQuit(lab_follow_step(&follow, otPlatAlarmMilliGetNow(), 1, kLan, 2, true, false, false, idle) ==
                     (elapsed < 3000 ? LAB_FOLLOW_WAIT : LAB_FOLLOW_RESTART));
    }
    if (renumber) {
        auto &leader = sInstance->Get<NetworkData::Leader>();
        VerifyOrQuit(!leader.ContainsOmrPrefix(previous) && leader.ContainsOmrPrefix(next));
        VerifyOrQuit(Slaac(previous, false) == oldAddress);
        nextAddress = Slaac(next, true);
        printf("NEW_OMR ");
        for (uint8_t byte : nextAddress.mFields.m8) printf("%02x", byte);
        putchar('\n');
    }
    VerifyOrQuit(lab_srp_start(sInstance));
    if (pending) {
        VerifyOrQuit(lab_srp_mdns_start(sInstance) && listening);
        lab_srp_mdns_addresses(sInstance, kLan, &local, 1);
        Browse();
        Poll(100);
        VerifyOrQuit(!otSrpServerGetNextHost(sInstance, nullptr));
        stage = "retry";
        Poll(30000);
        VerifyOrQuit(client.IsRunning() && client.GetServices().GetHead() == &service &&
                     service.GetState() == Srp::Client::kRegistered &&
                     proxy.GetCounters().mAdvTotal == before.mAdvTotal + 2 &&
                     proxy.GetCounters().mAdvSuccessful == before.mAdvSuccessful + 1);
        host = otSrpServerGetNextHost(sInstance, nullptr);
        VerifyOrQuit(host && !otSrpServerHostIsDeleted(host) && !otSrpServerGetNextHost(sInstance, host) &&
                     !strcmp(otSrpServerHostGetFullName(host), "awesomehost.default.service.arpa."));
        if (renumber) {
            uint8_t num;
            auto *addresses = otSrpServerHostGetAddresses(host, &num);
            VerifyOrQuit(num == 1 && AsCoreType(addresses) == nextAddress &&
                         Slaac(previous, false) == oldAddress && Slaac(next, true) == nextAddress);
        }
        entry = otSrpServerHostGetNextService(host, nullptr);
        VerifyOrQuit(entry && !otSrpServerServiceIsDeleted(entry) && !otSrpServerHostGetNextService(host, entry) &&
                     otSrpServerServiceMatchesInstanceName(entry, "office._demo._udp.default.service.arpa.") &&
                     otSrpServerServiceGetPort(entry) == 888);
        otSrpServerLeaseInfo lease{};
        otSrpServerServiceGetLeaseInfo(entry, &lease);
        VerifyOrQuit(lease.mLease == 180000 && otSrpServerServiceGetTtl(entry) == 180);
        uint16_t length;
        const uint8_t *txt = otSrpServerServiceGetTxtData(entry, &length);
        VerifyOrQuit(txt && length == 4 && !memcmp(txt, "\003v=2", 4));
        stage = "rebrowse";
        Browse();
        Poll(2000);
        stage = "cleanup";
        SuccessOrQuit(client.RemoveHostAndServices(true));
        Poll(15000);
        VerifyOrQuit(!otSrpServerGetNextHost(sInstance, nullptr));
        auto stats = lab_srp_mdns_stats();
        VerifyOrQuit(stats.rx == stats.tx_multicast + 3 && !stats.tx_unicast &&
                     !stats.tx_dropped && !stats.rx_dropped && !stats.open_failed);
        lab_srp_stop(sInstance);
        VerifyOrQuit(lab_srp_idle(sInstance) && lab_srp_mdns_idle(sInstance));
        puts("PENDING interrupted=1 rejected=1 retried=1");
        return;
    }
    Start();
    VerifyOrQuit(otSrpServerGetState(sInstance) == OT_SRP_SERVER_STATE_RUNNING);
    Browse();
    Poll(2000);
    VerifyOrQuit(!client.IsRunning() && !otSrpServerGetNextHost(sInstance, nullptr));

    stage = "fresh";
    client.EnableAutoStartMode(nullptr, nullptr);
    Poll(5000);
    VerifyOrQuit(client.IsRunning());
    SuccessOrQuit(client.SetHostName("replacement"));
    SuccessOrQuit(client.EnableAutoHostAddress());
    PrepareService1(service);
    service.mInstanceName = "studio";
    service.mName = "_demo._udp";
    service.mPort = 888;
    SuccessOrQuit(client.AddService(service));
    Poll(15000);
    VerifyOrQuit(service.GetState() == Srp::Client::kRegistered);
    host = otSrpServerGetNextHost(sInstance, nullptr);
    VerifyOrQuit(host && !otSrpServerHostIsDeleted(host) && !otSrpServerGetNextHost(sInstance, host));
    stage = "rebrowse";
    Browse();
    Poll(2000);
    auto stats = lab_srp_mdns_stats();
    VerifyOrQuit(stats.rx == stats.tx_multicast + 3 && !stats.tx_unicast &&
                 !stats.tx_dropped && !stats.rx_dropped && !stats.open_failed);
    lab_srp_stop(sInstance);
    VerifyOrQuit(lab_srp_idle(sInstance) && lab_srp_mdns_idle(sInstance));
}

#ifdef LAB_SRP_INTERPOSE
// Darwin lacks GNU ld --wrap. Call the firmware wrappers as the OT CLI
// would, then let their real entry points reach the unmodified SDK.
extern "C" {
void __wrap_otSrpServerSetEnabled(otInstance *, bool);
void __wrap_otSrpServerSetAutoEnableMode(otInstance *, bool);
void __wrap_otMdnsSetAutoEnableMode(otInstance *, bool);
void __real_otSrpServerSetEnabled(otInstance *ot, bool enable) { otSrpServerSetEnabled(ot, enable); }
void __real_otSrpServerSetAutoEnableMode(otInstance *ot, bool enable) { otSrpServerSetAutoEnableMode(ot, enable); }
void __real_otMdnsSetAutoEnableMode(otInstance *ot, bool enable) { otMdnsSetAutoEnableMode(ot, enable); }
}

static void CheckMdnsTakeover(bool manual)
{
    VerifyOrQuit(otMdnsIsEnabled(sInstance) && !otMdnsGetAutoEnableMode(sInstance));
    __wrap_otMdnsSetAutoEnableMode(sInstance, false);
    VerifyOrQuit(listening && lab_srp_mdns_active(sInstance) && !otMdnsGetAutoEnableMode(sInstance));

    // Same running InfraIf: OpenThread leaves the core enabled and never
    // calls the platform to close or reopen its socket. Clear auto mode
    // again before any worker, status or ownership check can observe it.
    __wrap_otMdnsSetAutoEnableMode(sInstance, true);
    VerifyOrQuit(otMdnsGetAutoEnableMode(sInstance) && otMdnsIsEnabled(sInstance) && !listening);
    if (manual) {
        SuccessOrQuit(otMdnsSetEnabled(sInstance, true, kLan));
    } else {
        __wrap_otMdnsSetAutoEnableMode(sInstance, false);
    }
    VerifyOrQuit(!otMdnsGetAutoEnableMode(sInstance) && otMdnsIsEnabled(sInstance) && !listening);
    VerifyOrQuit(lab_srp_owned(sInstance) && !lab_srp_mdns_active(sInstance) && !lab_srp_mdns_start(sInstance));
    lab_srp_stop(sInstance);
    VerifyOrQuit(lab_srp_idle(sInstance) && otMdnsIsEnabled(sInstance) && !listening);

    // Only the new controller may release its core. A fresh opt-in then works.
    SuccessOrQuit(otMdnsSetEnabled(sInstance, false, kLan));
    VerifyOrQuit(lab_srp_mdns_idle(sInstance) && lab_srp_start(sInstance));
    Poll(10000);
    Start();
    lab_srp_stop(sInstance);
    VerifyOrQuit(lab_srp_idle(sInstance) && lab_srp_mdns_idle(sInstance) && !listening);
}

static void CheckPendingControl()
{
    lab_srp_stop(sInstance);
    VerifyOrQuit(lab_srp_idle(sInstance) && lab_srp_mdns_idle(sInstance) && !listening);
    lab_srp_watch_follow(sInstance);
    __wrap_otSrpServerSetAutoEnableMode(sInstance, false);
    __wrap_otMdnsSetAutoEnableMode(sInstance, false);
    VerifyOrQuit(lab_srp_follow_untouched(sInstance));

    // No worker poll between the two writes. On a running interface the
    // pinned core stays enabled even though the idle lab refused its socket.
    __wrap_otMdnsSetAutoEnableMode(sInstance, true);
    VerifyOrQuit(otMdnsGetAutoEnableMode(sInstance) && otMdnsIsEnabled(sInstance) && !listening);
    __wrap_otMdnsSetAutoEnableMode(sInstance, false);
    VerifyOrQuit(!otMdnsGetAutoEnableMode(sInstance) && !lab_srp_follow_untouched(sInstance));
    SuccessOrQuit(otMdnsSetEnabled(sInstance, false, kLan));
    VerifyOrQuit(lab_srp_mdns_idle(sInstance) && !lab_srp_follow_untouched(sInstance));

    // A manual enable also changes core state before the socket refusal.
    lab_srp_watch_follow(sInstance);
    VerifyOrQuit(otMdnsSetEnabled(sInstance, true, kLan) == OT_ERROR_FAILED);
    VerifyOrQuit(otMdnsIsEnabled(sInstance) && !listening);
    SuccessOrQuit(otMdnsSetEnabled(sInstance, false, kLan));
    VerifyOrQuit(lab_srp_mdns_idle(sInstance) && !lab_srp_follow_untouched(sInstance));

    // Even the server's transient stopped state disappears before the
    // next observation. The original pending permission must stay revoked.
    lab_srp_watch_follow(sInstance);
    VerifyOrQuit(lab_srp_follow_untouched(sInstance));
    __wrap_otSrpServerSetEnabled(sInstance, true);
    VerifyOrQuit(otSrpServerGetState(sInstance) != OT_SRP_SERVER_STATE_DISABLED);
    __wrap_otSrpServerSetEnabled(sInstance, false);
    VerifyOrQuit(lab_srp_idle(sInstance) && lab_srp_mdns_idle(sInstance) && !listening);
    VerifyOrQuit(!lab_srp_follow_untouched(sInstance));
}

static void CheckOwnership(const char *mode)
{
    if (!strcmp(mode, "pending")) {
        CheckPendingControl();
        return;
    }
    if (!strcmp(mode, "mdns-auto") || !strcmp(mode, "mdns-manual")) {
        CheckMdnsTakeover(!strcmp(mode, "mdns-manual"));
        return;
    }
    const uint16_t port = otSrpServerGetPort(sInstance);
    VerifyOrQuit(port && lab_srp_owned(sInstance));
    __wrap_otSrpServerSetEnabled(sInstance, true);
    __wrap_otSrpServerSetAutoEnableMode(sInstance, false);
    VerifyOrQuit(listening && lab_srp_owned(sInstance) && otSrpServerGetPort(sInstance) == port);

    if (!strcmp(mode, "pause")) {
        // Losing a Network Data slot stops the socket without a new enable.
        otNetDataUnpublishDnsSrpService(sInstance);
        VerifyOrQuit(otSrpServerGetState(sInstance) == OT_SRP_SERVER_STATE_STOPPED &&
                     !otSrpServerGetPort(sInstance) && lab_srp_owned(sInstance));
        otNetDataPublishDnsSrpServiceUnicastMeshLocalEid(sInstance, port, 0);
        Poll(10000);
        VerifyOrQuit(otSrpServerGetPort(sInstance) == port && lab_srp_owned(sInstance) && listening);
        lab_srp_stop(sInstance);
        VerifyOrQuit(lab_srp_idle(sInstance) && lab_srp_mdns_idle(sInstance));
        return;
    }
    if (!strcmp(mode, "auto")) {
        // After initial routing policy evaluation, this takes control without
        // changing the listening port. Neither write is seen by a worker.
        __wrap_otSrpServerSetAutoEnableMode(sInstance, true);
        VerifyOrQuit(otSrpServerIsAutoEnableMode(sInstance));
        __wrap_otSrpServerSetAutoEnableMode(sInstance, false);
        VerifyOrQuit(!otSrpServerIsAutoEnableMode(sInstance) && otSrpServerGetPort(sInstance) == port);
    } else {
        const bool early = !strcmp(mode, "early");
        VerifyOrQuit(early || !strcmp(mode, "wrap"));
        // The pinned unicast range has 20 ports. Do not sample ownership
        // between writes, even while the replacement reports a zero port.
        for (unsigned i = 0; i < (early ? 1u : 20u); i++) {
            __wrap_otSrpServerSetEnabled(sInstance, false);
            __wrap_otSrpServerSetEnabled(sInstance, true);
        }
        VerifyOrQuit(otSrpServerGetState(sInstance) == OT_SRP_SERVER_STATE_STOPPED && !otSrpServerGetPort(sInstance));
        if (!early) {
            Poll(10000);
            VerifyOrQuit(otSrpServerGetPort(sInstance) == port);
        }
    }
    VerifyOrQuit(!listening && lab_srp_mdns_idle(sInstance));
    lab_srp_stop(sInstance);
    VerifyOrQuit(!lab_srp_owned(sInstance) && otSrpServerGetState(sInstance) != OT_SRP_SERVER_STATE_DISABLED);
    Poll(10000);
    VerifyOrQuit(otSrpServerGetState(sInstance) == OT_SRP_SERVER_STATE_RUNNING &&
                 (otSrpServerGetPort(sInstance) == port) == (strcmp(mode, "early") != 0));
    __wrap_otSrpServerSetEnabled(sInstance, false);
    VerifyOrQuit(lab_srp_idle(sInstance));
}
#endif

int main(int argc, char **argv)
{
    trial = argc == 2 && !strcmp(argv[1], "--trial");
    bool renumber = argc == 2 && !strcmp(argv[1], "--follow-renumber");
    acceptNd = renumber;
    bool pending = renumber || (argc == 2 && !strcmp(argv[1], "--follow-pending"));
    bool follow = pending || (argc == 2 && !strcmp(argv[1], "--follow"));
    bool missedProbe = argc == 2 && !strcmp(argv[1], "--missed-probe");
#ifdef LAB_SRP_INTERPOSE
    VerifyOrQuit(argc == 2 && !strncmp(argv[1], "--", 2));
    acceptNd = true;
#else
    VerifyOrQuit(argc == 1 || trial || follow || missedProbe);
#endif
    static const lab_mdns_backend backend = {Open, Close, Send, nullptr};
    InitTest();
#if OPENTHREAD_CONFIG_BORDER_AGENT_ENABLE
    sInstance->Get<MeshCoP::BorderAgent::Manager>().SetEnabled(false);
#endif
    SuccessOrQuit(otBorderRoutingInit(sInstance, kLan, true));
    SuccessOrQuit(otBorderRoutingSetEnabled(sInstance, true));
    Poll(30000);
    VerifyOrQuit(lab_srp_start(sInstance));
    Poll(10000);
    VerifyOrQuit(otSrpServerGetState(sInstance) == OT_SRP_SERVER_STATE_RUNNING);
#ifdef LAB_SRP_INTERPOSE
    stage = "ownership";
    VerifyOrQuit(lab_srp_mdns_bind(&backend, kLan));
    Start();
    CheckOwnership(argv[1] + 2);
    FinalizeTest();
    printf("PASS  native SRP ownership %s\n", argv[1] + 2);
    return 0;
#endif
    auto &client = sInstance->Get<Srp::Client>();
    client.SetLeaseInterval(180);
    client.EnableAutoStartMode(nullptr, nullptr);
    Poll(5000);
    VerifyOrQuit(client.IsRunning());
    SuccessOrQuit(client.SetHostName(trial ? "lab-node" : "awesomehost"));
    SuccessOrQuit(client.EnableAutoHostAddress());
    Srp::Client::Service service;
    if (trial) {
        Register(client, service, 1);
    } else {
        PrepareService1(service);
        service.mInstanceName = "office";
        service.mName = "_demo._udp";
        SuccessOrQuit(client.AddService(service));
        Poll(15000);
    }
    VerifyOrQuit(service.GetState() == Srp::Client::kRegistered && !listening);
    VerifyOrQuit(!sInstance->Get<Srp::AdvertisingProxy>().IsRunning());

    // Supply the independent decoder with the registered OMR address.
    otIp6Prefix omr;
    otRoutePreference preference;
    SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(sInstance, &omr, &preference));
    VerifyOrQuit(omr.mLength == 64);
    const otSrpServerHost *host = otSrpServerGetNextHost(sInstance, nullptr);
    VerifyOrQuit(host && !otSrpServerHostIsDeleted(host));
    uint8_t num;
    const otIp6Address *addresses = otSrpServerHostGetAddresses(host, &num);
    unsigned routable = 0;
    for (unsigned i = 0; i < num; i++) {
        if (memcmp(addresses[i].mFields.m8, omr.mPrefix.mFields.m8, 8)) continue;
        printf("OMR ");
        for (uint8_t b : addresses[i].mFields.m8) printf("%02x", b);
        putchar('\n');
        routable++;
    }
    VerifyOrQuit(routable);

    stage = "replay";
    VerifyOrQuit(lab_srp_mdns_bind(&backend, kLan));
    if (missedProbe) {
        checkProbeOrder = true;
        rejectProbe = true;
        VerifyOrQuit(lab_srp_mdns_start(sInstance) && listening);
        lab_srp_mdns_addresses(sInstance, kLan, &local, 1);
        Poll(1500); // Delay the worker past the normal three-probe sequence.
        VerifyOrQuit(probes == 1 && !responses && !listening);
        lab_srp_mdns_finish_stop(sInstance);
        VerifyOrQuit(lab_srp_mdns_idle(sInstance) && lab_srp_owned(sInstance));
        VerifyOrQuit(service.GetState() == Srp::Client::kRegistered);
        rejectProbe = false;
        probes = 0;
        Start();
        VerifyOrQuit(probes >= 3 && responses && service.GetState() == Srp::Client::kRegistered);
        lab_srp_stop(sInstance);
        FinalizeTest();
        puts("PASS  native mDNS stops after a rejected probe and probes again on explicit restart");
        return 0;
    }
    if (trial) {
        RunTrial(client, service);
        lab_srp_stop(sInstance);
        FinalizeTest();
        puts("PASS  native SRP trial");
        return 0;
    }
    Start();
    stage = "browse";
    Browse();
    Poll(1000);
    if (follow) {
        RunFollow(client, service, pending, renumber);
        FinalizeTest();
        puts(renumber ? "PASS  native SRP pending update retries on a replacement OMR" :
             pending ? "PASS  native SRP pending update retries after discovery restart" :
                       "PASS  native SRP follow clears live registrations and accepts a fresh service");
        return 0;
    }

    stage = "renamed";
    SuccessOrQuit(client.RemoveService(service));
    Poll(15000);
    VerifyOrQuit(service.GetState() == Srp::Client::kRemoved);
    PrepareService1(service);
    service.mName = "_demo._udp";
    service.mInstanceName = "studio";
    service.mPort = 888;
    SuccessOrQuit(client.AddService(service));
    Poll(15000);
    VerifyOrQuit(service.GetState() == Srp::Client::kRegistered);
    lab_srp_mdns_stop(sInstance);
    VerifyOrQuit(!listening && lab_srp_owned(sInstance));
    Poll(1000);
    stage = "restart";
    Start();
    stage = "expiry";
    client.ClearHostAndServices();
    Poll(190000);
    host = otSrpServerGetNextHost(sInstance, nullptr);
    VerifyOrQuit(host && otSrpServerHostIsDeleted(host));
    // An independent browse after the goodbye interval must find no service.
    stage = "expired";
    Browse();
    Poll(2000);
    lab_mdns_stats stats = lab_srp_mdns_stats();
    VerifyOrQuit(stats.rx == stats.tx_multicast + 2 && stats.tx_multicast &&
                 !stats.tx_unicast && !stats.tx_dropped && !stats.rx_dropped);
    lab_srp_stop(sInstance);
    VerifyOrQuit(!listening && !lab_srp_owned(sInstance));
    FinalizeTest();
    puts("PASS  native mDNS with the routing manager running");
    return 0;
}
