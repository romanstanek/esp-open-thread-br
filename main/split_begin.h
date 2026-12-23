// Server::ProcessQuery, before the first local SRP answer is appended.
// Keep the pinned service-name offset for PTR targets. A subtype is
// part of the question and PTR owner only, never the instance name.
if (response.mQuestions.IsFor(kRrTypePtr) && !mQuerySubscribe.IsSet() && mDiscoveryProxy.IsRunning()) {
    Name::Buffer type;
    response.ReadQueryName(type);
    const bool subtype = response.mOffsets.mServiceName != Response::kQueryNameOffset;
    const char *base = nullptr;
    if ((!subtype || response.QueryNameMatches(type)) && StripDomainName(type) == kErrorNone &&
        strlen(type) < sizeof(collectors[0].type))
        base = SplitBrowse::baseType(type, subtype);
    if (base) {
        for (unsigned i = 0; i < OT_ARRAY_LENGTH(collectors); ++i) {
            auto &slot = collectors[i];
            if (slot.query) continue;
            slot = {};
            slot.startedLocal = SplitBrowse::local(GetInstance(), response);
            slot.owner = &GetInstance();
            slot.query = response.mMessage.Get();
            memcpy(slot.type, type, strlen(type) + 1);
            StringWriter(slot.fullName, sizeof(slot.fullName)).Append("%s.%s", type, kDefaultDomainName);
            // Both browser strings must survive this call. Use the same
            // fixed storage for the optional subtype and base type.
            char *service = slot.type + (base - type);
            if (subtype) *strchr(slot.type, '.') = '\0';
            slot.browser = {service, subtype ? slot.type : nullptr,
                            Get<BorderRouter::InfraIf>().GetIfIndex(), callbacks[i]};
            if (otMdnsStartBrowser(slot.owner, &slot.browser) != OT_ERROR_NONE) {
                slot.query = nullptr;
                ExitNow(rcode = Header::kResponseServerFailure);
            }
            ProxyQueryInfo info;
            info.mQuestions = response.mQuestions;
            info.mMessageInfo = *aRequest.mMessageInfo;
            info.mExpireTime = TimerMilli::GetNow() + SplitBrowse::kWindow;
            info.mOffsets = response.mOffsets;
            info.mAction = kNoAction;
            if (slot.query->Append(info) != kErrorNone) {
                slot.close();
                ExitNow(rcode = Header::kResponseServerFailure);
            }
            slot.query->Write(0, response.mHeader);
            mProxyQueries.Enqueue(*response.mMessage.Release());
            mTimer.FireAtIfEarlier(info.mExpireTime);
            ExitNow();
        }
        ExitNow(rcode = Header::kResponseServerFailure);
    }
}
