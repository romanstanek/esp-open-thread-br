// Included only inside the pinned DNS-SD server translation unit. Callbacks
// run on the serialized OpenThread thread. No SRP record pointer is retained.
namespace {
struct SplitLookup {
    Message *query;
    enum Phase : uint8_t { kCollect, kCacheWalk, kWaiting } phase;
    uint16_t questionBytes;
    uint32_t ifIndex;
};

struct SplitBrowse : SplitLookup {
    static constexpr uint32_t kWindow = 500;
    struct Entry {
        char label[64];
        uint32_t ttl;
    };

    otInstance *owner;
    otMdnsBrowser browser;
    char type[48];
    char fullName[80];
    Entry remote[8];
    bool overflow;
    bool startedLocal;

    static const char *baseType(const char *name, bool subtype)
    {
        if (!subtype) return name;
        // The pinned proxy accepts a single subtype label before _sub.
        // Leave other shapes on the upstream path.
        const char *separator = StringFind(name, "._sub.", kStringCaseInsensitiveMatch);
        if (!separator || separator == name || separator != strchr(name, '.')) return nullptr;
        const char *base = separator + sizeof("._sub.") - 1;
        if (!*base || StringFind(base, "._sub.", kStringCaseInsensitiveMatch)) return nullptr;
        return base;
    }

    bool matches(const Srp::Server::Service &service) const
    {
        if (!browser.mSubTypeLabel)
            return StringMatch(fullName, service.GetServiceName(), kStringCaseInsensitiveMatch);
        for (uint16_t i = 0; i < service.GetNumberOfSubTypes(); ++i)
            if (StringMatch(fullName, service.GetSubTypeServiceNameAt(i), kStringCaseInsensitiveMatch)) return true;
        return false;
    }

    void receive(otInstance *instance, const otMdnsBrowseResult &result)
    {
        if (!query || owner != instance || result.mInfraIfIndex != browser.mInfraIfIndex ||
            !StringMatch(browser.mServiceType, result.mServiceType, kStringCaseInsensitiveMatch) ||
            (result.mSubTypeLabel == nullptr) != (browser.mSubTypeLabel == nullptr) ||
            (result.mSubTypeLabel && !StringMatch(browser.mSubTypeLabel, result.mSubTypeLabel,
                                                  kStringCaseInsensitiveMatch))) return;
        // A goodbye invalidates an earlier result even if the same name
        // has since appeared in the local registry.
        if (!result.mTtl) {
            for (auto &entry : remote)
                if (entry.ttl && StringMatch(entry.label, result.mServiceInstance, kStringCaseInsensitiveMatch))
                    entry.ttl = 0;
            return;
        }
        // Native mDNS can loop our own announcements back. Never hold
        // a local registration as a fallback after it has been removed.
        auto &server = AsCoreType(instance).Get<Srp::Server>();
        for (auto *h = server.GetNextHost(nullptr); h; h = server.GetNextHost(h)) {
            if (h->IsDeleted()) continue;
            for (const auto &service : h->GetServices()) {
                if (!service.IsDeleted() && matches(service) &&
                    StringMatch(service.GetInstanceLabel(), result.mServiceInstance, kStringCaseInsensitiveMatch))
                    return;
            }
        }
        Entry *empty = nullptr;
        for (auto &entry : remote) {
            if (!entry.ttl) empty = &entry;
            else if (StringMatch(entry.label, result.mServiceInstance, kStringCaseInsensitiveMatch)) {
                entry.ttl = result.mTtl;
                return;
            }
        }
        if (!empty || strlen(result.mServiceInstance) >= sizeof(empty->label)) {
            overflow = true;
            return;
        }
        memcpy(empty->label, result.mServiceInstance, strlen(result.mServiceInstance) + 1);
        empty->ttl = result.mTtl;
    }

    template <typename Reply>
    static bool local(Instance &instance, Reply &response, const char *label = nullptr)
    {
        auto &server = instance.Get<Srp::Server>();
        for (auto *item = server.GetNextHost(nullptr); item; item = server.GetNextHost(item)) {
            const auto &host = *item;
            if (host.IsDeleted()) continue;
            for (const auto &service : host.GetServices()) {
                if (!service.IsDeleted() && response.QueryNameMatchesService(service) &&
                    (!label || StringMatch(service.GetInstanceLabel(), label, kStringCaseInsensitiveMatch)))
                    return true;
            }
        }
        return false;
    }

    void close()
    {
        IgnoreError(otMdnsStopBrowser(owner, &browser));
        query = nullptr;
        owner = nullptr;
    }
};

// Each query has a distinct callback, including concurrent requests for
// the same type. Native mDNS replays existing cache entries at Start.
SplitBrowse collectors[4];
// A slow address lookup must not consume any of the browser slots.
SplitLookup directLookups[4];
// The optimized Thread client retries a combined lookup as SRV then
// TXT. Keep its concurrent TXT answer until SRV finishes waiting for AAAA.
struct SplitTxt : SplitLookup {
    Message *srv;
    TimeMilli deadline;
    bool held;
};
SplitTxt txtLookups[4];
SplitLookup *SplitFind(const Message &query)
{
    for (auto &slot : collectors)
        if (slot.query == &query) return &slot;
    for (auto &slot : directLookups)
        if (slot.query == &query) return &slot;
    for (auto &slot : txtLookups)
        if (slot.query == &query) return &slot;
    return nullptr;
}

bool SplitOwns(const Message &query) { return SplitFind(query) != nullptr; }

template <unsigned I> void ReceivePtr(otInstance *instance, const otMdnsBrowseResult *result)
{
    collectors[I].receive(instance, *result);
}
constexpr otPlatDnssdBrowseCallback callbacks[] = {ReceivePtr<0>, ReceivePtr<1>, ReceivePtr<2>, ReceivePtr<3>};
} // namespace
