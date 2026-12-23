// Server::ResolveByProxy, after an SRP miss with no application handler.
// A direct SRV question (alone or with TXT) can wait
// for AAAA just like the single-instance continuation of a PTR browse.
if (info.mQuestions.IsFor(kRrTypeSrv)) {
    for (auto &slot : directLookups) {
        if (slot.query) continue;
        slot.query = query;
        slot.phase = SplitLookup::kCacheWalk;
        slot.ifIndex = Get<BorderRouter::InfraIf>().GetIfIndex();
        slot.questionBytes = static_cast<uint16_t>(query->GetLength() - sizeof(info));
        mDiscoveryProxy.Resolve(*query, info);
        if (slot.query) slot.phase = SplitLookup::kWaiting;
        return;
    }
    // Never fall back to an unchecked response under load.
    Finalize(*query, Header::kResponseServerFailure);
    return;
}
if (info.mQuestions.IsFor(kRrTypeTxt) && QueryNameIsForDomain(*query, "_matter._tcp.default.service.arpa.")) {
    // Only bind a TXT request to an outstanding SRV-only lookup from
    // this same client socket. DNS IDs do not identify a pair, so a
    // second unpaired candidate makes the association ambiguous.
    ProxyQuery *match = nullptr;
    bool paired = false;
    Name::Buffer name;
    ReadQueryName(*query, name);
    for (ProxyQuery &other : mProxyQueries) {
        if (!SplitOwns(other)) continue;
        ProxyQueryInfo prior;
        prior.ReadFrom(other);
        if (!prior.mQuestions.IsFor(kRrTypeSrv) || prior.mQuestions.IsFor(kRrTypeTxt) ||
            prior.mMessageInfo.GetPeerPort() != info.mMessageInfo.GetPeerPort() ||
            prior.mMessageInfo.GetPeerAddr() != info.mMessageInfo.GetPeerAddr()) continue;
        if (!QueryNameMatches(other, name)) continue;
        bool taken = false;
        for (auto &txt : txtLookups) {
            if (txt.query && txt.srv == &other) taken = true;
        }
        if (taken) {
            paired = true;
            continue;
        }
        if (match) {
            Finalize(*query, Header::kResponseServerFailure);
            return;
        }
        match = &other;
    }
    if (!match && paired) {
        Finalize(*query, Header::kResponseServerFailure);
        return;
    }
    if (match) {
        for (auto &slot : txtLookups) {
            if (slot.query) continue;
            slot.query = query;
            slot.srv = match;
            slot.deadline = info.mExpireTime;
            slot.held = false;
            slot.phase = SplitLookup::kWaiting;
            slot.ifIndex = Get<BorderRouter::InfraIf>().GetIfIndex();
            slot.questionBytes = static_cast<uint16_t>(query->GetLength() - sizeof(info));
            mDiscoveryProxy.Resolve(*query, info);
            return;
        }
        Finalize(*query, Header::kResponseServerFailure);
        return;
    }
}
