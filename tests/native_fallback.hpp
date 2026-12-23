#pragma once

#include <openthread/udp.h>

// The public DNS-SD query iterator reports SRV, TXT and combined questions
// as RESOLVE. Observe the Thread-side UDP exchange before socket dispatch.
static struct {
    otUdpReceiver receiver;
    otMessageInfo request;
    uint16_t combinedId;
    unsigned step; // Combined question, SERVFAIL, SRV question, TXT question.
} fallback;

static void StartFallback(void)
{
    fallback = {};
    fallback.receiver.mHandler = [](void *, const otMessage *raw, const otMessageInfo *info) {
        constexpr uint16_t port = OPENTHREAD_CONFIG_DNSSD_SERVER_PORT;
        if (info->mSockPort != port && info->mPeerPort != port) return false;
        const Message &message = AsCoreType(raw);
        uint16_t offset = message.GetOffset();
        Dns::Header header;
        SuccessOrQuit(message.Read(offset, header));
        offset += sizeof(header);

        // Both separate questions must still be unanswered at retarget.
        VerifyOrQuit(fallback.step < 4);
        if (!fallback.step) fallback.request = *info;
        const auto &request = fallback.request;
        if (fallback.step == 1) {
            // The pinned server strips even the questions on SERVFAIL.
            VerifyOrQuit(header.GetType() == Dns::Header::kTypeResponse &&
                         header.GetResponseCode() == Dns::Header::kResponseServerFailure &&
                         header.GetMessageId() == fallback.combinedId &&
                         info->mPeerPort == port && info->mSockPort == request.mPeerPort &&
                         otIp6IsAddressEqual(&info->mPeerAddr, &request.mSockAddr) &&
                         otIp6IsAddressEqual(&info->mSockAddr, &request.mPeerAddr));
        } else {
            VerifyOrQuit(header.GetType() == Dns::Header::kTypeQuery &&
                         info->mSockPort == port && info->mPeerPort == request.mPeerPort &&
                         otIp6IsAddressEqual(&info->mPeerAddr, &request.mPeerAddr) &&
                         otIp6IsAddressEqual(&info->mSockAddr, &request.mSockAddr));
            if (!fallback.step) fallback.combinedId = header.GetMessageId();
            VerifyOrQuit(header.GetQuestionCount() == (fallback.step ? 1 : 2));
            for (unsigned i = 0; i < header.GetQuestionCount(); ++i) {
                Dns::Name::Buffer name;
                Dns::Question question;
                SuccessOrQuit(Dns::Name::ReadName(message, offset, name));
                SuccessOrQuit(message.Read(offset, question));
                offset += sizeof(question);
                const auto type = (i == 1 || fallback.step == 3)
                                      ? Dns::ResourceRecord::kTypeTxt : Dns::ResourceRecord::kTypeSrv;
                VerifyOrQuit(!strncmp(name, kNode, sizeof(kNode) - 1) && name[sizeof(kNode) - 1] == '.' &&
                             StringMatch(name + sizeof(kNode), kMatter) &&
                             question.GetClass() == Dns::ResourceRecord::kClassInternet && question.GetType() == type);
            }
        }
        ++fallback.step;
        return false;
    };
    SuccessOrQuit(otUdpAddReceiver(sInstance, &fallback.receiver));
}

static void CheckFallback(void)
{
    SuccessOrQuit(otUdpRemoveReceiver(sInstance, &fallback.receiver));
    VerifyOrQuit(fallback.step == 4);
}
