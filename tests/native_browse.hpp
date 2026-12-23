#pragma once

#include "net/dns_client.hpp"

// The pinned client owns the response only for the duration of the callback.
static const char kPrinterService[] = "_printer._tcp.default.service.arpa.";
static struct NativeBrowseResult {
    const char *service;
    uint32_t completed;
    unsigned callbacks;
    otError error;
    Dns::Name::LabelBuffer label;
    char host[256];
    uint8_t txt[256];
    Dns::Client::ServiceInfo info;
} sNativeBrowse;

static void NativeBrowseCallback(otError error, const otDnsBrowseResponse *answer, void *context)
{
    auto &result = *static_cast<NativeBrowseResult *>(context);
    result.callbacks++;
    result.completed = otPlatAlarmMilliGetNow();
    VerifyOrQuit(result.callbacks == 1);
    result.error = error;
    if (error != kErrorNone) return;

    const auto &response = AsCoreType(answer);
    char name[256];
    SuccessOrQuit(response.GetServiceName(name, sizeof(name)));
    VerifyOrQuit(StringMatch(name, result.service));
    // A negative answer can be NXDOMAIN or NOERROR with an empty answer.
    otError first = response.GetServiceInstance(0, result.label, sizeof(result.label));
    if (first == kErrorNotFound) return;
    SuccessOrQuit(first);
    Dns::Name::LabelBuffer extra;
    VerifyOrQuit(response.GetServiceInstance(1, extra, sizeof(extra)) == kErrorNotFound);

    auto &info = result.info;
    info.mHostNameBuffer = result.host;
    info.mHostNameBufferSize = sizeof(result.host);
    info.mTxtData = result.txt;
    info.mTxtDataSize = sizeof(result.txt);
    SuccessOrQuit(response.GetServiceInfo(result.label, info));
    Ip6::Address other;
    uint32_t ttl;
    VerifyOrQuit(response.GetHostAddress(result.host, 1, other, ttl) == kErrorNotFound);
}

static void BeginBrowse(NativeBrowseResult &result = sNativeBrowse, const char *service = kPrinterService)
{
    result = {};
    result.service = service;
    auto &client = sInstance->Get<Dns::Client>();
    // Override only this query so the server learned from SRP stays current.
    Dns::Client::QueryConfig config;
    config.Clear();
    config.mResponseTimeout = 120 * 1000;
    config.mNat64Mode = OT_DNS_NAT64_DISALLOW;
    SuccessOrQuit(client.Browse(service, NativeBrowseCallback, &result, &config));
}

static void CheckBrowse(const char *instance, const char *host, uint16_t port, const char *address,
                        const char *txt, unsigned maxTtl, const NativeBrowseResult &result = sNativeBrowse)
{
    VerifyOrQuit(result.callbacks == 1);
    if (!instance) {
        VerifyOrQuit((result.error == kErrorNotFound || result.error == kErrorNone) && !result.label[0]);
        return;
    }
    SuccessOrQuit(result.error);
    VerifyOrQuit(StringMatch(result.label, instance));
    char expectedHost[256];
    int length = snprintf(expectedHost, sizeof(expectedHost), "%s.default.service.arpa.", host);
    VerifyOrQuit(length > 0 && static_cast<size_t>(length) < sizeof(expectedHost));
    const auto &info = result.info;
    VerifyOrQuit(StringMatch(result.host, expectedHost) && info.mPort == port);
    Ip6::Address expected;
    SuccessOrQuit(expected.FromString(address));
    VerifyOrQuit(AsCoreType(&info.mHostAddress) == expected);
    size_t size = strlen(txt);
    VerifyOrQuit(!info.mTxtDataTruncated && info.mTxtDataSize == size + 1 && result.txt[0] == size);
    VerifyOrQuit(!memcmp(result.txt + 1, txt, size));
    VerifyOrQuit(info.mTtl && info.mTtl <= maxTtl);
    VerifyOrQuit(info.mHostAddressTtl && info.mHostAddressTtl <= maxTtl);
    VerifyOrQuit(info.mTxtDataTtl && info.mTxtDataTtl <= maxTtl);
}
