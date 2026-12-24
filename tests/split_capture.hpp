// Observe raw mDNS datagrams before Nexus LAN multicast delivery. Its UDP
// simulator uses hop limit 64 for both advertisements and browser queries.
#pragma once

struct SplitCapture {
    Node *const *routers;
    Node &lan;
    const char *phase = "both";

    static void Observe(const InfraIfPacketInfo &info, std::vector<uint8_t> &packet, PacketAction &, void *context)
    {
        auto &capture = *static_cast<SplitCapture *>(context);
        if (packet.size() < sizeof(Ip6::Header) + sizeof(Ip6::UdpHeader) || packet[6] != Ip6::kProtoUdp ||
            BigEndian::ReadUint16(&packet[40]) != 5353 || BigEndian::ReadUint16(&packet[42]) != 5353) return;
        unsigned source = info.mSrcNodeId == capture.routers[0]->GetId() ? 0 :
                          info.mSrcNodeId == capture.routers[1]->GetId() ? 1 : 2;
        VerifyOrQuit(source != 2 || info.mSrcNodeId == capture.lan.GetId());
        printf("mdns phase=%s ms=%u source=%u ip=", capture.phase, Core::Get().GetNow().GetValue(), source);
        for (auto byte : packet) printf("%02x", byte);
        putchar('\n');
    }

    void Probe()
    {
        // Exact fresh PTR browse from tools/discovery_trial.py, no known answers.
        static const char query[] = "\0\0\0\0\0\1\0\0\0\0\0\0\005_demo\004_udp\005local\0\0\014\0\1";
        Ip6::Address group;
        SuccessOrQuit(group.FromString("ff02::fb"));
        auto *message = lan.Get<Ip6::Ip6>().NewMessage();
        VerifyOrQuit(message);
        SuccessOrQuit(message->AppendBytes(query, sizeof(query) - 1));
        lan.mInfraIf.SendUdp(lan.mInfraIf.GetLinkLocalAddress(), group, 5353, 5353, *message);
    }

    void Pair(Core &sim)
    {
        Probe();
        sim.AdvanceTime(3000);
        Probe();
        sim.AdvanceTime(2000);
    }

    void Run(Core &sim, Node &right)
    {
        auto enable = [&](bool enabled) {
            for (unsigned i = 0; i < 2; ++i) {
                auto *instance = &routers[i]->GetInstance();
                CheckGrant(*routers[i]);
                VerifyOrQuit(otMdnsIsEnabled(instance) != enabled);
                SuccessOrQuit(otMdnsSetEnabled(instance, enabled, 1));
            }
            sim.AdvanceTime(5000);
        };
        // Match split_run: capture startup, then only settled probes
        // across disable and restore. Keep withdrawal in one trace.
        sim.SetInfraIfImpairmentHook(Observe, this);
        enable(true);
        Probe();
        sim.AdvanceTime(2000);
        for (bool enabled : {false, true}) {
            sim.SetInfraIfImpairmentHook(nullptr);
            enable(enabled);
            phase = enabled ? "restored" : "disabled";
            sim.SetInfraIfImpairmentHook(Observe, this);
            Pair(sim);
        }
        phase = "pre";
        Pair(sim);
        phase = "withdrawn";
        SuccessOrQuit(right.Get<Srp::Client>().RemoveHostAndServices(true));
        sim.AdvanceTime(182000);
        CheckGrant(*routers[0]);
        VerifyOrQuit(!otSrpServerGetNextHost(&routers[1]->GetInstance(), nullptr));
        Pair(sim);
        sim.SetInfraIfImpairmentHook(nullptr);
    }
};
