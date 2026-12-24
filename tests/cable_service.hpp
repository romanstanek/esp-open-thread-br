#pragma once
#include <openthread/udp.h>
#include "discovered_api.h"
#include "discovered_udp.hpp"

// UDP transport only. Each report carries a distinct byte so a delayed
// delivery of the first one cannot pass for a report after regrant.
struct CableService {
    Node *lan = nullptr;
    Ip6::Address host, dst;
    static unsigned Now() { return Core::Get().GetNow().GetValue(); }

    otUdpSocket sender{};
    bool granted = false, emittedUdp = false, atHost = false;
    unsigned sent = 0, atRouter = 0, started = 0, received = 0, acted = 0;
    bool controlSent = false, attemptedUdp = false, forwardedUdp = false, atChild = false;
    static constexpr uint8_t control = 0x39;
    uint8_t Token() const { return 0x59 + sent; }

    static void ReceiveControl(void *context, otMessage *message, const otMessageInfo *info)
    {
        auto &t = *static_cast<CableService *>(context);
        const auto offset = otMessageGetOffset(message);
        uint8_t byte;
        VerifyOrQuit(t.forwardedUdp && !t.atChild && !info->mIsHostInterface &&
                     info->mPeerPort == 49153 && info->mSockPort == 5540 &&
                     otIp6IsAddressEqual(&info->mPeerAddr, &t.host) && otIp6IsAddressEqual(&info->mSockAddr, &t.dst) &&
                     otMessageGetLength(message) == offset + 1 && otMessageRead(message, offset, &byte, 1) == 1 &&
                     byte == control);
        t.atChild = true;
        t.acted = Now() - t.started;
    }

    void SendControl()
    {
        VerifyOrQuit(sent && atRouter == sent && !controlSent && atHost == granted);
        auto *message = lan->Get<Ip6::Ip6>().NewMessage();
        VerifyOrQuit(message);
        SuccessOrQuit(message->AppendBytes(&control, 1));
        controlSent = true;
        lan->mInfraIf.SendUdp(host, dst, 49153, 5540, *message);
    }

    void ControlIngress(Node &router, const uint8_t *in)
    {
        VerifyOrQuit(controlSent && !attemptedUdp && in[7] == 64 && in[48] == control);
        CheckUdp(in, host, dst, 49153, 5540);
        attemptedUdp = true;
        uint8_t out[1280];
        int length = discovered_b.forward(true, in, 49, Now(), out);
        VerifyOrQuit(length == (granted ? 49 : 0));
        if (!length) return;
        auto *ot = &router.GetInstance();
        auto *packet = otIp6NewMessage(ot, nullptr);
        VerifyOrQuit(packet);
        otMessageSetOrigin(packet, OT_MESSAGE_ORIGIN_HOST_UNTRUSTED);
        otMessageSetLoopbackToHostAllowed(packet, false);
        SuccessOrQuit(otMessageAppend(packet, out, length));
        forwardedUdp = true;
        SuccessOrQuit(otIp6Send(ot, packet));
    }

    static bool LanPacket(Instance &instance, Message &message, void *context)
    {
        auto &t = *static_cast<CableService *>(context);
        uint8_t packet[49];
        if (message.GetLength() != sizeof(packet)) return false;
        SuccessOrQuit(message.Read(0, packet, sizeof(packet)));
        if (packet[6] != 17) return false;
        VerifyOrQuit(&instance == &t.lan->GetInstance() && t.emittedUdp && !t.atHost &&
                     packet[7] == 62 && packet[48] == t.Token());
        CheckUdp(packet, t.dst, t.host, 5540, 49153);
        t.atHost = true;
        t.received = Now() - t.started;
        return true;
    }

    void Grant()
    {
        VerifyOrQuit(!discovered_b.matter_enabled(Now()));
        discovered_b.arm_peer(dst.mFields.m8, Now());
        VerifyOrQuit(discovered_b.matter_enabled(Now()));
        granted = true;
    }

    void Start(Node &child, Node *client, const Ip6::Address &source, const Ip6::Address &target, bool allow)
    {
        VerifyOrQuit(!sent && !discovered_b.matter_enabled(Now()));
        lan = client;
        host = source;
        dst = target;
        started = Now();
        if (allow) Grant();
        lan->mInfraIf.SetIp6Hook(LanPacket, this);
        auto *ot = &child.GetInstance();
        otSockAddr local{};
        local.mPort = 5540;
        SuccessOrQuit(otUdpOpen(ot, &sender, ReceiveControl, this));
        SuccessOrQuit(otUdpBind(ot, &sender, &local, OT_NETIF_THREAD_INTERNAL));
        SendReport(child);
    }

    void SendReport(Node &child)
    {
        VerifyOrQuit(!atHost && !emittedUdp && !controlSent && sent == atRouter && sent < 2);
        auto *ot = &child.GetInstance();
        ++sent;
        const uint8_t token = Token();
        otMessageInfo info{};
        info.mSockAddr = dst;
        info.mPeerAddr = host;
        info.mPeerPort = 49153;
        info.mHopLimit = 64;
        auto *packet = otUdpNewMessage(ot, nullptr);
        VerifyOrQuit(packet);
        SuccessOrQuit(otMessageAppend(packet, &token, 1));
        SuccessOrQuit(otUdpSend(ot, &sender, packet, &info));
    }

    void Forward(Node &router, otMessage *message, const uint8_t *in)
    {
        VerifyOrQuit(sent && atRouter + 1 == sent && in[48] == Token() && in[7] == 63 &&
                     otMessageGetOrigin(message) == OT_MESSAGE_ORIGIN_THREAD_NETIF);
        CheckUdp(in, dst, host, 5540, 49153);
        ++atRouter;
        uint8_t out[1280];
        int len = discovered_b.forward(false, in, 49, Now(), out);
        VerifyOrQuit(len == (granted ? 49 : 0));
        if (len) {
            emittedUdp = true;
            SuccessOrQuit(router.mInfraIf.SendRawIp6(out, len));
        }
    }

    void Finish(Node &child, bool late)
    {
        printf("udp sent=%u router=%u emitted=%d host=%d\n", sent, atRouter, emittedUdp, atHost);
        VerifyOrQuit(sent == (late ? 2u : 1u) && atRouter == sent && emittedUdp == granted && atHost == granted);
        printf("report_ms=%u control_ms=%u\n", received, acted);
        printf("control sent=%d attempted=%d forwarded=%d child=%d\n", controlSent, attemptedUdp, forwardedUdp, atChild);
        VerifyOrQuit(controlSent && attemptedUdp && forwardedUdp == granted && atChild == granted);
        SuccessOrQuit(otUdpClose(&child.GetInstance(), &sender));
        lan->mInfraIf.SetIp6Hook(nullptr, nullptr);
        discovered_b.off();
    }
};
