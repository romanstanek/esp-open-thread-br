// Server::Response::Send. The proxy appends PTR, SRV, TXT and AAAA
// incrementally. An asynchronous last record can arrive after an update
// or goodbye invalidated an earlier one. Recheck outside the native mDNS
// callback so all records in this datagram have been processed.
for (auto &slot : collectors) {
    if (slot.query != mMessage.Get()) continue;
    if (slot.phase == SplitBrowse::kWaiting && rcode == Header::kResponseSuccess) {
        ProxyQueryInfo info;
        info.mQuestions = mQuestions;
        info.mMessageInfo = aMessageInfo;
        info.mExpireTime = TimerMilli::GetNow();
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
    slot.query = nullptr;
    break;
}
