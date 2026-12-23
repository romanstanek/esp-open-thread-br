#pragma once

static void PairedShutdown(const char *address)
{
    // Leave AAAA outstanding so SRV and its companion TXT must both
    // remain pending even after the LAN has supplied the service records.
    constexpr auto mode = OT_DNS_SERVICE_MODE_SRV_TXT_SEPARATE;
    NativeBrowseResult pending{}, fresh[4]{};
    if (publisher) Publish(kNode, "desk", 5540, nullptr, "T=1", kTtl, "_matter._tcp");
    else lab_srp_mdns_stop(sInstance);
    Tick(10000);
    unsigned before = receivedAnswers;
    if (publisher) CheckPublished();
    else {
        Start();
        ResolveMatter(pending, mode);
    }
    Tick(1500);
    if (!publisher) {
        VerifyOrQuit(receivedAnswers > before && !pending.callbacks);
        const otDnssdQuery *query = nullptr;
        for (unsigned i = 0; i < 2; ++i) {
            char name[OT_DNS_MAX_NAME_SIZE]{};
            query = otDnssdGetNextQuery(sInstance, query);
            VerifyOrQuit(query && otDnssdGetQueryTypeAndName(query, &name) == OT_DNSSD_QUERY_TYPE_RESOLVE);
            VerifyOrQuit(!strncmp(name, kNode, sizeof(kNode) - 1) && name[sizeof(kNode) - 1] == '.' &&
                         StringMatch(name + sizeof(kNode), kMatter));
        }
        VerifyOrQuit(!otDnssdGetNextQuery(sInstance, query));
        lab_srp_mdns_stop(sInstance);
    }
    Tick(500);
    if (!publisher) {
        VerifyOrQuit(!listening && !otDnssdGetNextQuery(sInstance, nullptr));
        CheckMatter(pending, address, 0);
        VerifyOrQuit(!pending.info.mTxtDataTtl);
    } else Publish(kNode, "desk", 5541, address, "T=2", kTtl, "_matter._tcp");

    // Reuse every slot after restart. A leaked SRV or TXT reservation
    // would prevent at least one pair from resolving the new tuple.
    Tick(10000);
    before = receivedAnswers;
    if (publisher) CheckPublished();
    else {
        Start();
        for (auto &result : fresh) ResolveMatter(result, mode);
    }
    Tick(8000);
    if (publisher) Withdraw();
    else {
        VerifyOrQuit(receivedAnswers > before && !otDnssdGetNextQuery(sInstance, nullptr));
        VerifyOrQuit(pending.callbacks == 1);
        for (const auto &result : fresh) CheckMatter(result, address, 5541);
    }
    Tick(5000);
}

static void UnpairedMatter(void)
{
    NativeBrowseResult txt{}, first{}, second{};
    if (publisher) Publish(kNode, "desk", 5540, nullptr, "T=1", kTtl, "_matter._tcp");
    else lab_srp_mdns_stop(sInstance);
    Tick(10000);
    if (publisher) CheckPublished();
    else {
        Start();
        ResolveMatter(txt, OT_DNS_SERVICE_MODE_TXT);
    }
    Tick(1500);
    if (!publisher) {
        VerifyOrQuit(txt.callbacks == 1 && !txt.error && txt.info.mTxtDataTtl && !txt.info.mPort &&
                     txt.info.mTxtDataSize == 4 && !memcmp(txt.txt, "\003T=1", 4));
        ResolveMatter(first, OT_DNS_SERVICE_MODE_SRV);
    }
    Tick(5500);
    if (!publisher) {
        VerifyOrQuit(!first.callbacks);
        ResolveMatter(second, OT_DNS_SERVICE_MODE_SRV_TXT_SEPARATE);
    }
    Tick(300);
    if (!publisher) {
        // Two incomplete SRV questions from this socket could own the
        // TXT. Refuse the ambiguous query before the older SRV expires.
        VerifyOrQuit(!first.callbacks && second.callbacks == 1 && second.error == kErrorFailed);
    }
    Tick(6500);
    if (!publisher) {
        VerifyOrQuit(first.callbacks == 1 && first.error == kErrorFailed && second.callbacks == 1);
        VerifyOrQuit(!otDnssdGetNextQuery(sInstance, nullptr));
    } else Withdraw();
    Tick(5000);
}
