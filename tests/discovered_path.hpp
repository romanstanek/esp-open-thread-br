// Independent OpenBR and lwIP state for each next hop. Nexus carries
// actual packets between the simulated Ethernet and Thread interfaces.
#pragma once
#include "discovered_api.h"
#include "discovered_udp.hpp"

struct WiredTrial {
    Node *gateway = nullptr, *client = nullptr;
    const DiscoveredApi &Policy(Node &node) const
    {
        VerifyOrQuit(&node == paths[0].node || &node == paths[1].node);
        return &node == paths[0].node ? discovered_a : discovered_b;
    }

    uint32_t armed = 0, survivorRenewed = 0;
    Ip6::Address host, endpoint;
    otUdpSocket listener{};
    uint8_t token = 0;
    unsigned attempted = 0, forwarded = 0, delivered = 0, returned = 0, emitted = 0, received = 0;
    uint32_t replyRouter = 0, requestAt = 0, returnAt = 0;
    uint16_t nextHop = 0;

    uint16_t servicePort = 0;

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
        CheckUdp(in, trial.host, trial.endpoint, 49153, trial.servicePort);
        ++trial.attempted;
        VerifyOrQuit(in[7] == 64 && in[48] == trial.token);
        trial.requestAt = Now();
        int length = trial.Policy(*trial.gateway).forward(true, in, sizeof(in), trial.requestAt, out);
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
            CheckUdp(in, trial.endpoint, trial.host, 5540, 49153);
            VerifyOrQuit(otThreadGetRloc16(&path.node->GetInstance()) == trial.nextHop);
            ++trial.returned;
            trial.replyRouter = path.node->GetId();
            trial.returnAt = Now();
            int length = trial.Policy(*path.node).forward(false, in, sizeof(in), trial.returnAt, out);
            if (length) {
                VerifyOrQuit(length == sizeof(in) && out[7] == 63);
                ++trial.emitted;
                SuccessOrQuit(path.node->mInfraIf.SendRawIp6(out, length));
            }
        }
        otMessageFree(message);
    }

    bool holdEcho = false;
    uint8_t pendingEcho = 0;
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
        if (trial.holdEcho) {
            VerifyOrQuit(!trial.pendingEcho);
            trial.pendingEcho = byte;
        } else {
            trial.SendEcho(byte);
        }
    }

    void SendEcho(uint8_t byte)
    {
        SuccessOrQuit(AsCoreType(publisher).Get<NetworkData::Leader>().RouteLookup(endpoint, host, nextHop));
        otMessageInfo reply{};
        reply.mPeerAddr = host;
        reply.mPeerPort = 49153;
        reply.mSockAddr = endpoint;
        reply.mHopLimit = 64;
        auto *packet = otUdpNewMessage(publisher, nullptr);
        VerifyOrQuit(packet);
        SuccessOrQuit(otMessageAppend(packet, &byte, 1));
        SuccessOrQuit(otUdpSend(publisher, &listener, packet, &reply));
    }

    otInstance *publisher = nullptr;
    void CheckPrefixes(Node &node)
    {
        Ip6::Prefix onLink, omr;
        otRoutePreference preference;
        SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(&node.GetInstance(), &onLink));
        SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(&node.GetInstance(), &omr, &preference));
        const auto *source = client->mInfraIf.FindAddress(onLink);
        VerifyOrQuit(source && *source == host && host.MatchesPrefix(onLink) && endpoint.MatchesPrefix(omr));
    }

    void Start(Node &lan, Node &peer, Node &a, Node &b, const Ip6::Address &resolved)
    {
        client = &lan;
        endpoint = resolved;
        Ip6::Prefix onLink;
        SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(&a.GetInstance(), &onLink));
        const auto *source = lan.mInfraIf.FindAddress(onLink);
        VerifyOrQuit(source);
        host = *source;
        CheckPrefixes(a);
        CheckPrefixes(b);
        armed = Now();
        discovered_a.init(host.mFields.m8, endpoint.mFields.m8, armed);
        discovered_b.init(host.mFields.m8, endpoint.mFields.m8, armed);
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

    // Identify the actual return path just before expiry. Renew only the
    // other router so that a denied reply cannot be mistaken for a lost request.
    void Split(Core &sim, Node &lan, Node &a, Node &b, uint16_t port)
    {
        sim.AdvanceTime(294000);
        Probe(sim, lan, a, port, true);
        Node &egress = replyRouter == a.GetId() ? a : b;
        Node &ingress = &egress == &a ? b : a;
        VerifyOrQuit(replyRouter == egress.GetId());
        if (&ingress == &b) survivorRenewed = Now();
        Policy(ingress).arm(Now());
        Probe(sim, lan, ingress, port, true, &egress);
        VerifyOrQuit(Now() - armed == 300000);
        Probe(sim, lan, egress, port, false);
        Probe(sim, lan, ingress, port, true, &egress, true);
        Policy(egress).arm(Now());
        Probe(sim, lan, ingress, port, true, &egress);
        Policy(egress).off();
        Probe(sim, lan, ingress, port, true, &egress, true);
        if (&egress == &b) survivorRenewed = Now();
        Policy(egress).arm(Now());
        Probe(sim, lan, ingress, port, true, &egress);
        // The standby loses its grant before the original server powers off.
        Policy(b).off();
    }

    void SendProbe(Core &sim, Node &lan, Node &via, uint16_t service, bool boundary = false)
    {
        gateway = &via;
        replyRouter = 0;
        requestAt = returnAt = 0;
        servicePort = service;
        VerifyOrQuit(token < 255);
        ++token;
        attempted = forwarded = delivered = returned = emitted = received = 0;
        auto *message = lan.Get<Ip6::Ip6>().NewMessage();
        VerifyOrQuit(message);
        SuccessOrQuit(message->AppendBytes(&token, 1));
        holdEcho = boundary;
        lan.mInfraIf.SendUdp(host, endpoint, 49153, service, *message);
        if (boundary) {
            // Give the endpoint a one-tick response floor even when TREL
            // delivers the request in the same tick. Never advance in Echo.
            sim.AdvanceTime(1);
            holdEcho = false;
            if (pendingEcho) {
                SendEcho(pendingEcho);
                pendingEcho = 0;
            }
            sim.AdvanceTime(2999);
        } else {
            sim.AdvanceTime(3000);
        }
        printf("wired token=%u via=%u attempts=%u forwarded=%u delivered=%u returned=%u received=%u reply_via=%u\n",
               token, via.GetId(), attempted, forwarded, delivered, returned, received, replyRouter);
    }

    void CheckProbe(bool allow, Node *expectedReturn, bool denyReply)
    {
        if (expectedReturn) VerifyOrQuit(replyRouter == expectedReturn->GetId());
        VerifyOrQuit(attempted == 1 && forwarded == allow && delivered == allow &&
                     returned == allow && emitted == (allow && !denyReply) && received == emitted);
    }

    void Probe(Core &sim, Node &lan, Node &via, uint16_t service, bool allow, Node *expectedReturn = nullptr, bool denyReply = false)
    {
        SendProbe(sim, lan, via, service);
        CheckProbe(allow, expectedReturn, denyReply);
    }

    void TimedProbe(Core &sim, Node &lan, Node &via, uint16_t service)
    {
        // A request just before expiry may still reach the publisher while
        // the independent return-direction check rejects the response.
        const uint32_t grant = survivorRenewed ? survivorRenewed : armed;
        SendProbe(sim, lan, via, service);
        VerifyOrQuit(attempted == 1 && requestAt >= grant);
        const uint32_t requestAge = requestAt - grant;
        const bool allow = requestAge < 300000;
        if (allow) VerifyOrQuit(returnAt >= requestAt);
        CheckProbe(allow, allow ? &via : nullptr, allow && returnAt - grant >= 300000);
        printf("wired_age request_ms=%u return_ms=%d\n", requestAge, allow ? int(returnAt - grant) : -1);
    }

    void BoundaryProbe(Core &sim, Node &lan, Node &via, uint16_t service, bool rearm)
    {
        const uint32_t grant = rearm ? Now() : armed;
        if (rearm) Policy(via).arm(grant);
        SendProbe(sim, lan, via, service, true);
        CheckProbe(true, &via, !rearm);
        VerifyOrQuit(requestAt - grant == (rearm ? 0u : 299999u) &&
                     returnAt > requestAt && returnAt - requestAt <= 3000);
        printf("wired_boundary request_ms=%u return_ms=%u floor_ms=1\n", requestAt - grant, returnAt - grant);
    }
};
