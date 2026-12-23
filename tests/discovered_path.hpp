// Single serialized OpenBR policy instance shared by the simulated next hops.
// The Thread and infrastructure packets themselves travel through Nexus.
#pragma once
extern "C" {
void discovered_init(const uint8_t *, const uint8_t *, uint32_t);
void discovered_arm(uint32_t);
void discovered_off(void);
int discovered_forward(bool, const uint8_t *, uint16_t, uint32_t, uint8_t *);
}

struct WiredTrial {
    Node *gateway = nullptr, *client = nullptr;
    uint32_t armed = 0;
    Ip6::Address host, endpoint;
    otUdpSocket listener{};
    uint8_t token = 0;
    unsigned attempted = 0, forwarded = 0, delivered = 0, returned = 0, received = 0;
    uint32_t replyRouter = 0;

    static uint32_t Now() { return Core::Get().GetNow().GetValue(); }

    static bool Ingress(Instance &instance, Message &message, void *context)
    {
        auto &trial = *static_cast<WiredTrial *>(context);
        uint8_t in[49], out[1280];
        if (message.GetLength() != sizeof(in)) return false;
        SuccessOrQuit(message.Read(0, in, sizeof(in)));
        if (in[6] != 17) return false;
        if (!memcmp(in + 24, trial.host.mFields.m8, 16) && in[40] == 0x15 && in[41] == 0xa4) {
            VerifyOrQuit(&instance == &trial.client->GetInstance() && !memcmp(in + 8, trial.endpoint.mFields.m8, 16) &&
                         in[42] == 0xc0 && in[43] == 1 && in[48] == trial.token && in[7] == 63);
            ++trial.received;
            return true;
        }
        if (memcmp(in + 24, trial.endpoint.mFields.m8, 16)) return false;
        // Nexus fans traffic for Thread destinations out to every node.
        // Consume every copy, including the publisher's direct LAN copy.
        if (&instance != &trial.gateway->GetInstance()) return true;
        ++trial.attempted;
        VerifyOrQuit(in[7] == 64 && in[48] == trial.token);
        int length = discovered_forward(true, in, sizeof(in), Now(), out);
        if (!length) return true;
        VerifyOrQuit(length == sizeof(in) && out[7] == 63);
        ++trial.forwarded;
        auto *packet = otIp6NewMessage(&instance, nullptr);
        VerifyOrQuit(packet);
        otMessageSetOrigin(packet, OT_MESSAGE_ORIGIN_HOST_UNTRUSTED);
        otMessageSetLoopbackToHostAllowed(packet, false);
        SuccessOrQuit(otMessageAppend(packet, out, length));
        SuccessOrQuit(otIp6Send(&instance, packet));
        return true;
    }

    struct ReturnPath { WiredTrial *trial; Node *node; } paths[2];
    static void Reply(otMessage *message, void *context)
    {
        auto &path = *static_cast<ReturnPath *>(context);
        auto &trial = *path.trial;
        uint8_t in[49], out[1280];
        if (otMessageGetLength(message) == sizeof(in) &&
            otMessageRead(message, 0, in, sizeof(in)) == sizeof(in) &&
            in[6] == 17 && !memcmp(in + 24, trial.host.mFields.m8, 16)) {
            VerifyOrQuit(otMessageGetOrigin(message) == OT_MESSAGE_ORIGIN_THREAD_NETIF &&
                         in[7] == 64 && in[48] == trial.token);
            ++trial.returned;
            trial.replyRouter = path.node->GetId();
            int length = discovered_forward(false, in, sizeof(in), Now(), out);
            VerifyOrQuit(length == sizeof(in) && out[7] == 63);
            SuccessOrQuit(path.node->mInfraIf.SendRawIp6(out, length));
        }
        otMessageFree(message);
    }

    static void Echo(void *context, otMessage *message, const otMessageInfo *info)
    {
        auto &trial = *static_cast<WiredTrial *>(context);
        auto offset = otMessageGetOffset(message);
        uint8_t byte;
        VerifyOrQuit(otMessageGetLength(message) == offset + 1 && otMessageRead(message, offset, &byte, 1) == 1);
        VerifyOrQuit(!info->mIsHostInterface && info->mHopLimit == 63 &&
                     info->mPeerPort == 49153 && info->mSockPort == 5540 && byte == trial.token &&
                     otIp6IsAddressEqual(&info->mPeerAddr, &trial.host) &&
                     otIp6IsAddressEqual(&info->mSockAddr, &trial.endpoint));
        ++trial.delivered;
        otMessageInfo reply{};
        reply.mPeerAddr = trial.host;
        reply.mPeerPort = info->mPeerPort;
        reply.mSockAddr = trial.endpoint;
        reply.mHopLimit = 64;
        auto *packet = otUdpNewMessage(trial.publisher, nullptr);
        VerifyOrQuit(packet);
        SuccessOrQuit(otMessageAppend(packet, &byte, 1));
        SuccessOrQuit(otUdpSend(trial.publisher, &trial.listener, packet, &reply));
    }

    otInstance *publisher = nullptr;
    void Start(Node &lan, Node &peer, Node &a, Node &b, const Ip6::Address &resolved)
    {
        client = &lan;
        endpoint = resolved;
        Ip6::Prefix onLink;
        SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(&a.GetInstance(), &onLink));
        const auto *source = lan.mInfraIf.FindAddress(onLink);
        VerifyOrQuit(source);
        host = *source;
        armed = Now();
        discovered_init(host.mFields.m8, endpoint.mFields.m8, armed);
        for (Node *node : {&a, &b, &peer, &lan}) node->mInfraIf.SetIp6Hook(Ingress, this);
        unsigned i = 0;
        for (Node *node : {&a, &b}) {
            paths[i] = {this, node};
            otIp6SetReceiveCallback(&node->GetInstance(), Reply, &paths[i++]);
            otIp6SetReceiveFilterEnabled(&node->GetInstance(), true);
        }
        publisher = &peer.GetInstance();
        otSockAddr local{};
        local.mPort = 5540;
        SuccessOrQuit(otUdpOpen(publisher, &listener, Echo, this));
        SuccessOrQuit(otUdpBind(publisher, &listener, &local, OT_NETIF_THREAD_INTERNAL));
    }

    void Probe(Core &sim, Node &lan, Node &via, uint16_t service, bool allow)
    {
        gateway = &via;
        replyRouter = 0;
        ++token;
        attempted = forwarded = delivered = returned = received = 0;
        auto *message = lan.Get<Ip6::Ip6>().NewMessage();
        VerifyOrQuit(message);
        SuccessOrQuit(message->AppendBytes(&token, 1));
        lan.mInfraIf.SendUdp(host, endpoint, 49153, service, *message);
        sim.AdvanceTime(3000);
        printf("wired token=%u via=%u attempts=%u forwarded=%u delivered=%u returned=%u received=%u reply_via=%u\n",
               token, via.GetId(), attempted, forwarded, delivered, returned, received, replyRouter);
        if (allow && token > 1) VerifyOrQuit(replyRouter == via.GetId());
        VerifyOrQuit(attempted == 1 && forwarded == allow && delivered == allow && returned == allow && received == allow);
    }
};
