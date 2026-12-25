#pragma once
// Query only macOS LocalOnly records. The DNS client, server and proxy are
// the pinned OpenThread simulation; no host or Thread network socket is used.
namespace {
struct MatterLookup {
    char service[64], host[20], ip[INET6_ADDRSTRLEN];
    uint16_t port;
    uint32_t ttl;
    uint8_t txt;
};

void MatterService(DNSServiceRef, DNSServiceFlags flags, uint32_t index, DNSServiceErrorType error,
                   const char *name, const char *host, uint16_t port, uint16_t length,
                   const unsigned char *txt, void *context)
{
    auto &lookup = *static_cast<MatterLookup *>(context);
    VerifyOrQuit(!error && index == kScope && !(flags & kDNSServiceFlagsMoreComing));
    VerifyOrQuit(!strcmp(name, lookup.service) && strlen(host) == 19 &&
                 strspn(host, "0123456789ABCDEF") == 12 && !strcmp(host + 12, ".local."));
    VerifyOrQuit(length == 1 && txt[0] == 0);
    lookup.txt = txt[0];
    lookup.port = ntohs(port);
    VerifyOrQuit(lookup.port >= 1024 && lookup.port != 5353 && lookup.port != 5540);
    memcpy(lookup.host, host, sizeof(lookup.host));
}

void MatterAddress(DNSServiceRef, DNSServiceFlags flags, uint32_t index, DNSServiceErrorType error,
                   const char *name, uint16_t type, uint16_t cls, uint16_t length,
                   const void *data, uint32_t ttl, void *context)
{
    auto &lookup = *static_cast<MatterLookup *>(context);
    VerifyOrQuit(!error && index == kScope && !strcmp(name, lookup.host));
    VerifyOrQuit((flags & kDNSServiceFlagsAdd) && !(flags & kDNSServiceFlagsMoreComing) && ttl);
    VerifyOrQuit(type == kDNSServiceType_AAAA && cls == kDNSServiceClass_IN && length == 16);
    const auto *bytes = static_cast<const uint8_t *>(data);
    const uint8_t zero[8] = {};
    VerifyOrQuit(bytes[0] == 0xfd && memcmp(bytes + 8, zero, sizeof(zero)));
    VerifyOrQuit(inet_ntop(AF_INET6, data, lookup.ip, sizeof(lookup.ip)));
    lookup.ttl = ttl;
}

void MatterResult(DNSServiceRef ref)
{
    pollfd fd = {DNSServiceRefSockFD(ref), POLLIN, 0};
    VerifyOrQuit(fd.fd >= 0 && poll(&fd, 1, 4000) == 1 && fd.revents == POLLIN);
    VerifyOrQuit(!DNSServiceProcessResult(ref));
    DNSServiceRefDeallocate(ref);
}

bool MacMatterLookup(Dns::Client &client, const char *label, MatterLookup &lookup, int pauseFd)
{
    const char *hex = "0123456789ABCDEF";
    VerifyOrQuit(strlen(label) == 33 && strspn(label, hex) == 16 && label[16] == '-' &&
                 strspn(label + 17, hex) == 16);
    kType = "_matter._tcp";
    kDomainType = "_matter._tcp.default.service.arpa.";
    snprintf(lookup.service, sizeof(lookup.service), "%s.%s.local.", label, kType);
    ResetPlatDnssdApiInfo();
    sResolveServiceInfo.Reset();
    SuccessOrQuit(client.ResolveServiceAndHostAddress(label, kDomainType, ServiceCallback, sInstance));
    AdvanceTime(10);
    VerifyOrQuit(Calls(0, 0, 1, 0, 0, 0, 0, 0) && sStartIf == kInfraIfIndex);
    VerifyOrQuit(sStartSrvResolverInfo.ServiceInstanceMatches(label) && sStartSrvResolverInfo.ServiceTypeMatches(kType));
    DNSServiceRef ref;
    VerifyOrQuit(!DNSServiceResolve(&ref, 0, kScope, label, kType, "local.", MatterService, &lookup));
    MatterResult(ref);
    VerifyOrQuit(lookup.port);
    char host[13];
    snprintf(host, sizeof(host), "%.12s", lookup.host);
    // DNSServiceResolve supplies SRV and TXT together without TTLs.
    Service(sStartSrvResolverInfo.mCallback, label, host, 120, kInfraIfIndex, lookup.port);
    VerifyOrQuit(sStartTxtResolverInfo.ServiceInstanceMatches(label) && sStartTxtResolverInfo.ServiceTypeMatches(kType));
    Text(sStartTxtResolverInfo.mCallback, label, 120, kInfraIfIndex, &lookup.txt, 1);
    VerifyOrQuit(sStartIp6AddrResolverInfo.HostNameMatches(host));
    if (pauseFd >= 0) {
        // Test barrier between the two independent LocalOnly observations.
        VerifyOrQuit(dprintf(pauseFd, "ADDRESS\n") == 8 && getchar() == 'A');
    }
    VerifyOrQuit(!DNSServiceQueryRecord(&ref, 0, kScope, lookup.host, kDNSServiceType_AAAA,
                                        kDNSServiceClass_IN, MatterAddress, &lookup));
    MatterResult(ref);
    VerifyOrQuit(lookup.ttl);
    Address(sStartIp6AddrResolverInfo.mCallback, host, lookup.ip, lookup.ttl, nullptr, 0, kInfraIfIndex);
    VerifyOrQuit(Calls(0, 0, 1, 1, 1, 1, 1, 1));
    VerifyOrQuit(sResolveServiceInfo.mCallbackCount == 1 && !sResolveServiceInfo.mError);
    VerifyOrQuit(sResolveServiceInfo.mNumHostAddresses == 1);
    const auto &info = sResolveServiceInfo.mInfo;
    char expected[48];
    snprintf(expected, sizeof(expected), "%s.default.service.arpa.", host);
    Ip6::Address ip;
    SuccessOrQuit(ip.FromString(lookup.ip));
    VerifyOrQuit(StringMatch(info.mHostNameBuffer, expected) && info.mPort == lookup.port);
    VerifyOrQuit(info.mTxtDataSize == 1 && info.mTxtData[0] == 0 && info.mTxtDataTtl);
    VerifyOrQuit(info.mTtl && info.mHostAddressTtl && AsCoreType(&info.mHostAddress) == ip);
    VerifyOrQuit(sResolveServiceInfo.mHostAddresses[0] == ip);
    // Return the client's answer, after checking the entire translation.
    VerifyOrQuit(inet_ntop(AF_INET6, &info.mHostAddress, lookup.ip, sizeof(lookup.ip)));
    lookup.port = info.mPort;

    // A publisher can restart under the same operational name and host
    // between SRV and AAAA. Never export a stale port with a new address.
    MatterLookup current = {};
    memcpy(current.service, lookup.service, sizeof(current.service));
    VerifyOrQuit(!DNSServiceResolve(&ref, 0, kScope, label, kType, "local.", MatterService, &current));
    MatterResult(ref);
    return current.port == lookup.port && !strcmp(current.host, lookup.host);
}
} // namespace
