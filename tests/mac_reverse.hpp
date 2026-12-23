#pragma once
// macOS local-only DNS-SD observations drive the pinned proxy's callbacks.
// No Ethernet interface or Thread radio is opened by this executable.
#include <arpa/inet.h>
#include <dns_sd.h>
#include <poll.h>
#include <unistd.h>

namespace {
constexpr uint32_t kScope = kDNSServiceInterfaceIndexLocalOnly;
struct MacRecords {
    char labels[2][32], host[32], fqdn[48], ip[INET6_ADDRSTRLEN];
    bool present[2], hasAddress, resolved, updating, updated;
    unsigned selected;
    uint16_t port;
    uint8_t txt[4];
    uint32_t ttl;
} lan;

void ObserveBrowse(DNSServiceRef, DNSServiceFlags flags, uint32_t index, DNSServiceErrorType error,
                   const char *name, const char *type, const char *domain, void *)
{
    VerifyOrQuit(!error && index == kScope && !strcmp(type, "_obrbench._udp.") && !strcmp(domain, "local."));
    for (unsigned i = 0; i < 2; ++i) {
        if (strcmp(name, lan.labels[i])) continue;
        bool add = flags & kDNSServiceFlagsAdd;
        VerifyOrQuit(!lan.updating && lan.present[i] != add);
        lan.present[i] = add;
    }
}

void ObserveAddress(DNSServiceRef, DNSServiceFlags flags, uint32_t index, DNSServiceErrorType error,
                    const char *name, uint16_t type, uint16_t cls, uint16_t length,
                    const void *data, uint32_t ttl, void *)
{
    VerifyOrQuit(!error && index == kScope && !strcmp(name, lan.fqdn));
    VerifyOrQuit(type == kDNSServiceType_AAAA && cls == kDNSServiceClass_IN && length == 16);
    VerifyOrQuit(inet_ntop(AF_INET6, data, lan.ip, sizeof(lan.ip)) && !strcmp(lan.ip, "fd11::42"));
    bool add = flags & kDNSServiceFlagsAdd;
    VerifyOrQuit(!lan.updating && lan.hasAddress != add);
    lan.hasAddress = add;
    lan.ttl = ttl;
}

void ObserveService(DNSServiceRef, DNSServiceFlags, uint32_t index, DNSServiceErrorType error,
                    const char *name, const char *host, uint16_t port, uint16_t length,
                    const unsigned char *txt, void *)
{
    char expected[96];
    snprintf(expected, sizeof(expected), "%s._obrbench._udp.local.", lan.labels[lan.selected]);
    VerifyOrQuit(!error && index == kScope && !strcmp(name, expected) && !strcmp(host, lan.fqdn));
    VerifyOrQuit(ntohs(port) == 12345 + lan.selected && length == sizeof(lan.txt));
    VerifyOrQuit(txt[0] == 3 && txt[1] == 'v' && txt[2] == '=' && txt[3] == (lan.selected ? '2' : lan.updated ? '3' : '1'));
    memcpy(lan.txt, txt, length);
    lan.port = ntohs(port);
    lan.resolved = true;
}

void Pump(DNSServiceRef browse, DNSServiceRef address, DNSServiceRef resolve = nullptr)
{
    DNSServiceRef refs[] = {browse, address, resolve};
    pollfd fds[3] = {};
    unsigned count = resolve ? 3 : 2;
    for (unsigned i = 0; i < count; ++i) {
        fds[i].fd = DNSServiceRefSockFD(refs[i]);
        fds[i].events = POLLIN;
    }
    VerifyOrQuit(poll(fds, count, 5000) > 0);
    for (unsigned i = 0; i < count; ++i) {
        if (!fds[i].revents) continue;
        VerifyOrQuit(fds[i].revents == POLLIN && !DNSServiceProcessResult(refs[i]));
    }
}

void ResolveMac(DNSServiceRef browse, DNSServiceRef address, unsigned i)
{
    const char *label = lan.labels[i];
    VerifyOrQuit(sStartSrvResolverInfo.ServiceInstanceMatches(label));
    DNSServiceRef resolve;
    lan.selected = i;
    lan.resolved = false;
    VerifyOrQuit(!DNSServiceResolve(&resolve, 0, kScope, label, kType, "local.", ObserveService, nullptr));
    while (!lan.resolved) Pump(browse, address, resolve);
    DNSServiceRefDeallocate(resolve);
    VerifyOrQuit(lan.present[i] && !lan.present[1 - i] && lan.hasAddress && lan.ttl);
    Service(sStartSrvResolverInfo.mCallback, label, lan.host, 120, kInfraIfIndex, lan.port);
    VerifyOrQuit(sStartTxtResolverInfo.ServiceInstanceMatches(label));
    Text(sStartTxtResolverInfo.mCallback, label, 120, kInfraIfIndex, lan.txt, sizeof(lan.txt));
    VerifyOrQuit(sStartIp6AddrResolverInfo.HostNameMatches(lan.host));
    Address(sStartIp6AddrResolverInfo.mCallback, lan.host, lan.ip, lan.ttl, nullptr, 0, kInfraIfIndex);
}

void CheckMacResult(const otDnsServiceInfo &info)
{
    char expectedHost[80];
    snprintf(expectedHost, sizeof(expectedHost), "%s.default.service.arpa.", lan.host);
    Ip6::Address ip;
    SuccessOrQuit(ip.FromString(lan.ip));
    VerifyOrQuit(StringMatch(info.mHostNameBuffer, expectedHost) && info.mPort == lan.port);
    VerifyOrQuit(info.mTxtDataSize == sizeof(lan.txt) && !memcmp(info.mTxtData, lan.txt, sizeof(lan.txt)));
    VerifyOrQuit(AsCoreType(&info.mHostAddress) == ip && info.mHostAddressTtl && info.mTxtDataTtl && info.mTtl);
}

void StartMac(DNSServiceRef &browse, DNSServiceRef &address)
{
    VerifyOrQuit(!DNSServiceBrowse(&browse, 0, kScope, kType, "local.", ObserveBrowse, nullptr));
    VerifyOrQuit(!DNSServiceQueryRecord(&address, 0, kScope, lan.fqdn, kDNSServiceType_AAAA,
                                        kDNSServiceClass_IN, ObserveAddress, nullptr));
}

// A TXT-only update does not cause a PTR browse notification. Observe
// the changed record before asking the proxy for another fresh answer.
void ObserveUpdate(DNSServiceRef, DNSServiceFlags flags, uint32_t index, DNSServiceErrorType error,
                   const char *name, uint16_t type, uint16_t cls, uint16_t length,
                   const void *data, uint32_t ttl, void *expected)
{
    VerifyOrQuit(!error && index == kScope && !strcmp(name, static_cast<const char *>(expected)));
    VerifyOrQuit(type == kDNSServiceType_TXT && cls == kDNSServiceClass_IN && length == 4);
    if (!memcmp(data, "\003v=1", 4)) return;
    VerifyOrQuit(!memcmp(data, "\003v=3", 4) && (flags & kDNSServiceFlagsAdd) && ttl);
    lan.updated = true;
}

void MacReverse(Dns::Client &client, const char *token)
{
    VerifyOrQuit(strlen(token) == 8 && strspn(token, "0123456789abcdef") == 8);
    alarm(30);
    kType = "_obrbench._udp";
    kDomainType = "_obrbench._udp.default.service.arpa.";
    snprintf(lan.labels[0], sizeof(lan.labels[0]), "desk-%s", token);
    snprintf(lan.labels[1], sizeof(lan.labels[1]), "lamp-%s", token);
    snprintf(lan.host, sizeof(lan.host), "obr-%s", token);
    snprintf(lan.fqdn, sizeof(lan.fqdn), "%s.local.", lan.host);
    DNSServiceRef browse, address;
    StartMac(browse, address);
    for (unsigned phase = 0; phase < 3; ++phase) {
        const unsigned i = phase == 2 ? 1 : 0;
        if (phase == 1) {
            // A LocalOnly query started before UpdateRecord can return
            // only the old value. Wait for the publisher's acknowledgment.
            pollfd ack = {STDIN_FILENO, POLLIN, 0};
            VerifyOrQuit(poll(&ack, 1, 5000) == 1 && ack.revents == POLLIN && getchar() == 'U');
            DNSServiceRef txt;
            char name[96];
            snprintf(name, sizeof(name), "%s._obrbench._udp.local.", lan.labels[0]);
            VerifyOrQuit(!DNSServiceQueryRecord(&txt, 0, kScope, name, kDNSServiceType_TXT,
                                                kDNSServiceClass_IN, ObserveUpdate, name));
            while (!lan.updated) Pump(browse, address, txt);
            DNSServiceRefDeallocate(txt);
        }
        if (i == 1) {
            // The Mac observes the rename while the simulated interface is down.
            while (lan.present[0] || !lan.present[1]) Pump(browse, address);
            Browse(client);
            CheckPartialAnswer(0);
            VerifyOrQuit(Calls(0, 0, 0, 0, 0, 0, 0, 0));
            DNSServiceRefDeallocate(address);
            DNSServiceRefDeallocate(browse);
            lan.present[1] = lan.hasAddress = false;
            SuccessOrQuit(otPlatInfraIfStateChanged(sInstance, kInfraIfIndex, true));
            AdvanceTime(10);
            StartMac(browse, address);
        }
        Browse(client);
        VerifyOrQuit(Calls(1, 0, 0, 0, 0, 0, 0, 0) && sStartBrowserInfo.ServiceTypeMatches(kType));
        while (!lan.present[i] || lan.present[1 - i] || !lan.hasAddress) Pump(browse, address);
        const char *label = lan.labels[i];
        // DNSServiceBrowse and DNSServiceResolve do not supply TTLs.
        Found(sStartBrowserInfo.mCallback, label, 120, kInfraIfIndex);
        ResolveMac(browse, address, i);
        VerifyOrQuit(Calls(1, 1, 1, 1, 1, 1, 1, 1));
        VerifyOrQuit(sBrowseInfo.mCallbackCount == 1 && !sBrowseInfo.mError && sBrowseInfo.mNumInstances == 1);
        VerifyOrQuit(StringMatch(sBrowseInfo.mInstanceLabel, label));
        CheckMacResult(sBrowseInfo.mServiceInfo);

        // Match the bench's separate "dns servicehost" after each browse.
        ResetPlatDnssdApiInfo();
        sResolveServiceInfo.Reset();
        SuccessOrQuit(client.ResolveServiceAndHostAddress(label, kDomainType, ServiceCallback, sInstance));
        AdvanceTime(10);
        VerifyOrQuit(Calls(0, 0, 1, 0, 0, 0, 0, 0));
        ResolveMac(browse, address, i);
        VerifyOrQuit(Calls(0, 0, 1, 1, 1, 1, 1, 1));
        VerifyOrQuit(sResolveServiceInfo.mCallbackCount == 1 && !sResolveServiceInfo.mError);
        VerifyOrQuit(sResolveServiceInfo.mNumHostAddresses == 1);
        CheckMacResult(sResolveServiceInfo.mInfo);
        lan.updating = phase == 0;
        if (phase == 1) {
            SuccessOrQuit(otPlatInfraIfStateChanged(sInstance, kInfraIfIndex, false));
            AdvanceTime(10);
        }
        puts(phase == 0 ? "BENCH desk" : phase == 1 ? "BENCH updated" : "BENCH lamp");
        fflush(stdout);
    }
    Browse(client);
    while (lan.present[1] || lan.hasAddress) Pump(browse, address);
    VerifyOrQuit(!lan.present[0] && Calls(1, 0, 0, 0, 0, 0, 0, 0));
    Found(sStartBrowserInfo.mCallback, lan.labels[1], 0, kInfraIfIndex);
    AdvanceTime(7000);
    VerifyOrQuit(Calls(1, 1, 0, 0, 0, 0, 0, 0));
    VerifyOrQuit(sBrowseInfo.mCallbackCount == 1 && !sBrowseInfo.mError && !sBrowseInfo.mNumInstances);
    DNSServiceRefDeallocate(address);
    DNSServiceRefDeallocate(browse);
    puts("BENCH removed");
}
} // namespace
