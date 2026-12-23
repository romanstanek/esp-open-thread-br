// Server::Response::Send. The proxy appends PTR, SRV, TXT and AAAA
// incrementally. An asynchronous last record can arrive after an update
// or goodbye invalidated an earlier one. Recheck outside the native mDNS
// callback so all records in this datagram have been processed.
if (auto *slot = SplitFind(*mMessage)) {
    if (slot->phase == SplitLookup::kWaiting && rcode == Header::kResponseSuccess) {
        ProxyQueryInfo info;
        info.mQuestions = mQuestions;
        info.mMessageInfo = aMessageInfo;
        info.mExpireTime = TimerMilli::GetNow();
        for (auto &txt : txtLookups) {
            if (&txt != slot || !txt.srv) continue;
            txt.held = true;
            info.mExpireTime = txt.deadline;
        }
        info.mOffsets = mOffsets;
        info.mAction = kNoAction;
        if (mMessage->Append(info) == kErrorNone) {
            mMessage->Write(0, mHeader);
            Get<Server>().mProxyQueries.Enqueue(*mMessage.Release());
            Get<Server>().mTimer.FireAtIfEarlier(info.mExpireTime);
            return;
        }
        rcode = Header::kResponseServerFailure;
        SetResponseCode(rcode);
    }
    slot->query = nullptr;
}
// Wake the TXT cache walk only on the final SRV send. Never send a
// second response recursively from a native resolver callback.
for (auto &txt : txtLookups) {
    if (!txt.query || txt.srv != mMessage.Get()) continue;
    txt.srv = nullptr;
    if (!txt.held) continue;
    ProxyQueryInfo info;
    info.ReadFrom(*txt.query);
    info.mExpireTime = TimerMilli::GetNow();
    info.UpdateIn(*txt.query);
    Get<Server>().mTimer.FireAtIfEarlier(info.mExpireTime);
}
