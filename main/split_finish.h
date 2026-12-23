// Server::Finalize, after detaching the pending message from its queue.
auto *pending = SplitFind(aQuery);
if (pending && pending->phase == SplitLookup::kWaiting) {
    auto &slot = *pending;
    do {
        // Either the native query timed out/stopped or split_send.h
        // scheduled a cache walk after an asynchronous completion.
        slot.query = nullptr;
        // If the TXT timer fires before its SRV has completed, never
        // let the saved TXT escape independently at the deadline.
        for (auto &txt : txtLookups) {
            if (&slot == &txt && txt.srv && txt.held) aResponseCode = Header::kResponseServerFailure;
        }
        if (aResponseCode != Header::kResponseSuccess || response.IsEmpty()) break;
        response.mHeader.SetAnswerCount(0);
        response.mHeader.SetAdditionalRecordCount(0);
        if (aQuery.SetLength(slot.questionBytes) != kErrorNone || response.ParseQueryName() != kErrorNone) {
            aResponseCode = Header::kResponseServerFailure;
            break;
        }
        const auto &infra = Get<BorderRouter::InfraIf>();
        if (!otMdnsIsEnabled(&GetInstance()) || !mDiscoveryProxy.IsRunning() ||
            !infra.IsRunning() || infra.GetIfIndex() != slot.ifIndex) break;
        info.mOffsets = response.mOffsets;
        info.mAction = kNoAction;
        aQuery.Write(0, response.mHeader);
        if (aQuery.Append(info) != kErrorNone) {
            aResponseCode = Header::kResponseServerFailure;
            break;
        }
        slot.query = &aQuery;
        slot.phase = SplitLookup::kCacheWalk;
        mProxyQueries.Enqueue(*response.mMessage.Release());
        mDiscoveryProxy.Resolve(aQuery, info);
        if (!slot.query) return; // Complete synchronous reply sent.
        // No second wait. Cancel any remaining lookup and keep only
        // records that are still in the cache during this one walk.
        info.ReadFrom(aQuery);
        RemoveQueryAndPrepareResponse(aQuery, info, response);
        slot.query = nullptr;
        // A partial operational Matter answer lets the client carry the
        // old SRV into a separate AAAA lookup even if the service moves.
        // Complete cache hits already returned above. Require a fresh
        // lookup for this service instead of handing out a partial tuple.
        if (info.mQuestions.IsFor(kRrTypeSrv) && !response.IsEmpty() &&
            response.QueryNameIsForDomain("_matter._tcp.default.service.arpa.")) {
            aResponseCode = Header::kResponseServerFailure;
        }
    } while (false);
}
for (auto &slot : collectors) {
    if (slot.query != &aQuery) continue;
    slot.close();
    if (aResponseCode != Header::kResponseSuccess) break;
    response.mSection = kAnswerSection;
    const auto &infra = Get<BorderRouter::InfraIf>();
    if (info.mExpireTime <= TimerMilli::GetNow() && otMdnsIsEnabled(&GetInstance()) &&
        infra.IsRunning() && infra.GetIfIndex() == slot.browser.mInfraIfIndex) {
        if (slot.overflow) aResponseCode = Header::kResponseServerFailure;
        // Without local matches, let the stock proxy follow a single PTR
        // through SRV, TXT and AAAA, or wait for a delayed first response.
        // Preserve the original query deadline and avoid resubscribing on
        // shutdown, local withdrawal or a change of application handler.
        if (!slot.startedLocal && !slot.overflow && !mQuerySubscribe.IsSet() &&
            mDiscoveryProxy.IsRunning() && !SplitBrowse::local(GetInstance(), response)) {
            unsigned count = 0;
            for (const auto &entry : slot.remote)
                if (entry.ttl) ++count;
            static_assert(kQueryTimeout > SplitBrowse::kWindow, "Browse must leave time for resolution");
            info.mExpireTime += kQueryTimeout - SplitBrowse::kWindow;
            if (count <= 1 && TimerMilli::GetNow() < info.mExpireTime) {
                slot.ifIndex = slot.browser.mInfraIfIndex;
                slot.questionBytes = aQuery.GetLength();
                if (aQuery.Append(info) != kErrorNone) {
                    aResponseCode = Header::kResponseServerFailure;
                    break;
                }
                slot.query = &aQuery;
                slot.phase = SplitLookup::kCacheWalk;
                mProxyQueries.Enqueue(*response.mMessage.Release());
                mTimer.FireAtIfEarlier(info.mExpireTime);
                mDiscoveryProxy.Resolve(aQuery, info); // May respond synchronously.
                if (slot.query) slot.phase = SplitLookup::kWaiting;
                return;
            }
        }
        for (const auto &entry : slot.remote) {
            if (!entry.ttl || SplitBrowse::local(GetInstance(), response, entry.label)) continue;
            if (response.AppendPtrRecord(entry.label, DiscoveryProxy::CapTtl(entry.ttl)) != kErrorNone) {
                aResponseCode = Header::kResponseServerFailure;
                break;
            }
        }
    }
    // Re-read current SRP records. Upstream appends the optional
    // additional section only for a single answer across both sources.
    Error status = response.ResolveBySrp();
    if (status == kErrorNone) ++mCounters.mResolvedBySrp;
    else if (status != kErrorNotFound) aResponseCode = Header::kResponseServerFailure;
    break;
}
