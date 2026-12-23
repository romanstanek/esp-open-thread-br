#pragma once
#include <openthread/udp.h>
#include "thread/network_data.hpp"
#include "thread/tmf.hpp"

// Udp::HandleMessage calls receivers after checksum validation and before
// socket dispatch. The optional negative control consumes just the first
// matching acknowledgment before the CoAP client processes it.
struct ManagerCommit
{
    uint64_t request = 0, ack = 0;
    bool suppress = false;

    void Start(otInstance *leader, otInstance *live)
    {
        VerifyOrQuit(!a && !b && leader != live && otThreadGetDeviceRole(leader) == OT_DEVICE_ROLE_LEADER &&
                     otThreadGetDeviceRole(live) == OT_DEVICE_ROLE_ROUTER &&
                     otThreadGetPartitionId(leader) == otThreadGetPartitionId(live));
        a = leader;
        b = live;
        AsCoreType(a).Get<Mle::Mle>().ComposeAloc(Mle::Aloc16::ForLeader(), aloc);
        rloc = AsCoreType(b).Get<Mle::Mle>().GetMeshLocalRloc();
        post.mHandler = ObservePost;
        response.mHandler = ObserveAck;
        post.mContext = response.mContext = this;
        SuccessOrQuit(otUdpAddReceiver(a, &post));
        SuccessOrQuit(otUdpAddReceiver(b, &response));
    }

    void BeforeCut()
    {
        SuccessOrQuit(otUdpRemoveReceiver(a, &post));
        VerifyOrQuit(request && (!ack || ack >= request));
        a = nullptr;
    }

    void Stop()
    {
        SuccessOrQuit(otUdpRemoveReceiver(b, &response));
        VerifyOrQuit(!a && (!ack || ack >= request));
    }

private:
    otInstance *a = nullptr, *b = nullptr;
    otUdpReceiver post{}, response{};
    Ip6::Address aloc, rloc;
    uint8_t key[10]{}; // CoAP message ID and token
    unsigned keyLength = 0;

    static bool Matches(const otMessageInfo &info, const Ip6::Address &src, const Ip6::Address &dst)
    {
        return info.mPeerPort == Tmf::kUdpPort && info.mSockPort == Tmf::kUdpPort &&
               AsCoreType(&info.mPeerAddr) == src && AsCoreType(&info.mSockAddr) == dst;
    }

    static bool ObservePost(void *ctx, const otMessage *msg, const otMessageInfo *info)
    {
        auto &c = *static_cast<ManagerCommit *>(ctx);
        if (!Matches(*info, c.rloc, c.aloc)) return false;
        // Pinned SendServerDataNotification writes the URI options for
        // a/sd followed by the payload marker and Network Data TLV (10).
        // RLOC-only child cleanup and unrelated TMF requests do not match.
        static const uint8_t path[] = {0xb1, 'a', 0x02, 's', 'd', 0xff, 10};
        uint8_t bytes[288];
        unsigned n = otMessageRead(msg, otMessageGetOffset(msg), bytes, sizeof(bytes));
        if (n < 4 || (bytes[0] & 0xf0) != 0x40 || bytes[1] != 2) return false;
        unsigned token = bytes[0] & 15;
        unsigned lengthAt = 4 + token + sizeof(path);
        if (token > 8 || n <= lengthAt || memcmp(bytes + 4 + token, path, sizeof(path))) return false;
        uint8_t length = bytes[lengthAt];
        VerifyOrQuit(lengthAt + 1 + length <= n);
        NetworkData::NetworkData data(AsCoreType(c.a), bytes + lengthAt + 1, length);
        NetworkData::Iterator it = NetworkData::kIteratorInit;
        NetworkData::ExternalRouteConfig route;
        Ip6::Prefix ula;
        SuccessOrQuit(ula.FromString("fc00::/7"));
        while (data.GetNext(it, otThreadGetRloc16(c.b), route) == kErrorNone)
        {
            if (route.GetPrefix() != ula || !route.mStable || route.mPreference != OT_ROUTE_PREFERENCE_LOW) continue;
            if (!c.request)
            {
                c.request = Core::Get().GetNowMicro64();
                c.keyLength = 2 + token;
                memcpy(c.key, bytes + 2, c.keyLength);
            }
            break;
        }
        return false;
    }

    static bool ObserveAck(void *ctx, const otMessage *msg, const otMessageInfo *info)
    {
        auto &c = *static_cast<ManagerCommit *>(ctx);
        if (!c.request || c.ack || !Matches(*info, c.aloc, c.rloc)) return false;
        uint8_t bytes[12];
        unsigned n = otMessageRead(msg, otMessageGetOffset(msg), bytes, sizeof(bytes));
        // Piggybacked ACK 2.04 Changed, not a link-layer or empty ACK.
        if (n == 2 + c.keyLength && bytes[0] == 0x60 + c.keyLength - 2 && bytes[1] == 0x44 &&
            !memcmp(bytes + 2, c.key, c.keyLength))
        {
            c.ack = Core::Get().GetNowMicro64();
            return c.suppress;
        }
        return false;
    }
};
