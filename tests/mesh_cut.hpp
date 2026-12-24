// Remove the preferred nonleader silently. Ingress switches immediately,
// independent of any Ethernet host's gateway detection time.
#include <openthread/dataset.h>

// Full-size mesh probes use separate identifiers from the host and ping sender.
// A fresh pair is required at each decision boundary.
struct PeerChecks
{
    Node &sender;
    Node *peers[2];
    unsigned sent = 0, received = 0;

    static void VerifyEcho(otMessage *msg, const Ip6::Icmp6Header &icmp, bool high)
    {
        uint8_t header[2];
        VerifyOrQuit(icmp.GetCode() == 0 && otMessageGetLength(msg) - otMessageGetOffset(msg) == 1232 &&
                     otMessageRead(msg, 0, header, sizeof(header)) == sizeof(header));
        const unsigned dscp = ((header[0] & 15) << 2) | (header[1] >> 6);
        VerifyOrQuit(dscp == (high ? 32u : 0u) &&
                     AsCoreType(msg).GetPriority() == (high ? Message::kPriorityHigh : Message::kPriorityNormal));
    }

    void Send(unsigned round, unsigned peer, bool priority = false)
    {
        const unsigned id = round * 2 + peer;
        VerifyOrQuit(id < 24 && !(sent & (1u << id)));
        sent |= 1u << id;
        if (priority)
        {
            // Same payload and addressing as Node::SendEchoRequest.
            auto &icmp = sender.Get<Ip6::Icmp>();
            auto *msg = icmp.NewMessage();
            VerifyOrQuit(msg);
            SuccessOrQuit(msg->SetLength(1232));
            SuccessOrQuit(msg->SetPriority(Message::kPriorityHigh));
            Ip6::MessageInfo info;
            info.SetPeerAddr(peers[peer]->Get<Mle::Mle>().GetMeshLocalEid());
            info.SetSockAddr(sender.Get<Mle::Mle>().GetMeshLocalEid());
            info.SetHopLimit(64);
            SuccessOrQuit(icmp.SendEchoRequest(*msg, info, 60000 + id));
            return;
        }
        sender.SendEchoRequest(peers[peer]->Get<Mle::Mle>().GetMeshLocalEid(), 60000 + id, 1232, 64,
                               &sender.Get<Mle::Mle>().GetMeshLocalEid());
    }

    static void Request(void *ctx, otMessage *msg, const otMessageInfo *info, const otIcmp6Header *header)
    {
        auto &t = *static_cast<Trial *>(ctx);
        if (AsCoreType(&info->mPeerAddr) == t.live.Get<Mle::Mle>().GetMeshLocalEid())
        {
            const auto &icmp = *AsCoreTypePtr(header);
            VerifyOrQuit(icmp.GetType() == Ip6::Icmp6Header::kTypeEchoRequest &&
                         icmp.GetId() >= 60000 && icmp.GetId() < 60024 &&
                         AsCoreType(&info->mSockAddr) == t.peer.Get<Mle::Mle>().GetMeshLocalEid());
            VerifyEcho(msg, icmp, t.highChecks && icmp.GetId() >= 60004);
            return;
        }
        Trial::Request(ctx, msg, info, header);
    }

    static void HostReceive(otMessage *message, void *context)
    {
        // The host callback also sees a copy of local mesh traffic.
        // Only the ICMP handler below scores replies addressed to B.
        const auto &path = *static_cast<Trial::Path *>(context);
        otIp6Address dst;
        if (otMessageRead(message, 24, &dst, sizeof(dst)) == sizeof(dst) &&
            otIp6IsAddressEqual(&dst, otThreadGetMeshLocalEid(&path.node.GetInstance())))
            otMessageFree(message);
        else Trial::Reply(message, context);
    }

    static void Reply(void *ctx, otMessage *msg, const otMessageInfo *info, const otIcmp6Header *header)
    {
        auto &checks = *static_cast<PeerChecks *>(ctx);
        const auto &icmp = *AsCoreTypePtr(header);
        if (icmp.GetType() != Ip6::Icmp6Header::kTypeEchoReply) return;
        for (unsigned peer : {0u, 1u})
        {
            if (AsCoreType(&info->mPeerAddr) != checks.peers[peer]->Get<Mle::Mle>().GetMeshLocalEid()) continue;
            const unsigned id = icmp.GetId() - 60000;
            VerifyOrQuit(id < 24 && id % 2 == peer && (checks.sent & (1u << id)) &&
                         !(checks.received & (1u << id)) &&
                         AsCoreType(&info->mSockAddr) == checks.sender.Get<Mle::Mle>().GetMeshLocalEid());
            VerifyEcho(msg, icmp, false);
            checks.received |= 1u << id;
        }
    }
};

#include "mesh_restore.hpp"
#include "mesh_ingress.hpp"

// A late packet may arrive while a subsequent slot is being measured.
// Resolve it against the original send, independent of the active Trial.
struct CutWire
{
    ReturnWire wire;
    Trial &path;
    CutIngress *host;
    bool healthy;
    unsigned sizes[41]{};
    bool viaA[41]{};

    static void Packet(const InfraIfPacketInfo &info, std::vector<uint8_t> &bytes, PacketAction &action, void *ctx)
    {
        auto &cut = *static_cast<CutWire *>(ctx);
        if (cut.host) CutIngress::Observe(info, bytes, action, cut.host);
        if (bytes.size() < 48 || bytes[6] != 58 || bytes[40] != 129) return;
        const unsigned seq = bytes[47];
        const bool viaA = info.mSrcNodeId == cut.path.old.GetId();
        VerifyOrQuit(seq >= 5 && seq <= 40 && cut.sizes[seq] == bytes.size() &&
                     ((cut.healthy && viaA) || info.mSrcNodeId == cut.path.live.GetId()) &&
                     info.mDstNodeId == cut.path.lan.GetId() &&
                     bytes[44] == 0 && bytes[45] == 123 && bytes[46] == 0 &&
                     !memcmp(bytes.data() + 24, &cut.path.host, 16));
        auto &f = cut.wire.frames[seq];
        VerifyOrQuit(f.sent && !f.emitted && !memcmp(bytes.data() + 8, &f.src, 16));
        cut.viaA[seq] = viaA;
        f.emitted = ReturnWire::Clock();
        action.mDrop = f.drop;
        if (f.targetUs)
        {
            VerifyOrQuit(f.sent + f.targetUs > f.emitted);
            action.mDelayUs = f.sent + f.targetUs - f.emitted;
        }
    }
};

// Drop ACK-requested data from one peer to B during that peer's
// full-size check. Keep the other peer and the reverse link intact.
struct PeerFade
{
    unsigned tx, rx, hits = 0;

    static void Drop(const RadioPacketInfo &info, std::vector<uint8_t> &frame, PacketAction &action, void *context)
    {
        auto &fade = *static_cast<PeerFade *>(context);
        if (info.mTxNodeId == fade.tx && info.mRxNodeId == fade.rx && !info.mIsAck &&
            !frame.empty() && (frame[0] & 0x27) == 0x21)
        {
            action.mDrop = true;
            ++fade.hits;
        }
    }
};

struct PeerSchedule
{
    bool active = false, opposite = false;
    unsigned phase = 0;
    bool follow = false, pauseChecks = false, gated = false;

    static PeerSchedule For(const char *name)
    {
        if (!strcmp(name, "host-now") || !strcmp(name, "host-one") || !strcmp(name, "host-three") ||
            !strcmp(name, "host-six") || !strcmp(name, "host-sticky") || !strcmp(name, "host-delay"))
            return {true, true, 0, true, true};
        if (!strcmp(name, "lan-full") || !strcmp(name, "lan-high") || !strcmp(name, "lan-small") ||
            !strcmp(name, "lan-drop") || !strcmp(name, "lan-at") || !strcmp(name, "lan-late"))
            return {true, true, 0, true, true};
        if (!strcmp(name, "follow")) return {true, true, 0, true, false};
        if (!strcmp(name, "follow-quiet") || !strcmp(name, "follow-extend") || !strcmp(name, "follow-small"))
            return {true, true, 0, true, true};
        if (!strcmp(name, "opposite")) return {true, true, 0};
        if (!strcmp(name, "opposite250")) return {true, true, 250};
        if (!strcmp(name, "phase125")) return {true, false, 125};
        if (!strcmp(name, "phase250")) return {true, false, 250};
        if (!strcmp(name, "phase375")) return {true, false, 375};
        return {!strcmp(name, "miss-first") || !strcmp(name, "heartbeat-only") || !strcmp(name, "retry-first") ||
                !strcmp(name, "prompt-first") || !strcmp(name, "early-first"), false, 0};
    }
};

static int MeshCut(Core &sim, Trial &x, Trial &y, const char *mode, bool xFirst, bool quiet, bool monitor, bool witness,
                   PeerChecks *checks, const char *fault, const char *policy, PeerSchedule schedule, bool mirror,
                   CutIngress *hostPath)
{
    Node &a = x.old, &b = x.live;
    auto *live = &b.GetInstance();
    const auto partition = otThreadGetPartitionId(live);
    const auto rb = otThreadGetRloc16(live);
    Trial::Path left[] = {{x, a, discovered_a}, {y, a, discovered_a}};
    Trial::Path right[] = {{x, b, discovered_b}, {y, b, discovered_b}};
    unsigned seq = 0;
    const auto ra = otThreadGetRloc16(&a.GetInstance());
    const bool stop = !strcmp(mode, "healthy-stop");
    const bool outage = stop || !strcmp(mode, "healthy-outage");
    const bool loss = outage || !strcmp(mode, "healthy-loss");
    const bool healthy = loss || !strcmp(mode, "healthy-clear");
    auto expired = [](Trial &t) { return otLinkGetCounters(&t.peer.GetInstance())->mTxDirectMaxRetryExpiry; };
    auto stable = [&]() {
        VerifyOrQuit(b.Get<Mle::Mle>().IsLeader() && otThreadGetRloc16(live) == rb);
        for (Node *node : {&b, &x.peer, &y.peer})
            VerifyOrQuit(otThreadGetPartitionId(&node->GetInstance()) == partition);
        VerifyOrQuit(x.peer.Get<Mle::Mle>().IsRouter() && y.peer.Get<Mle::Mle>().IsRouter());
        if (healthy) VerifyOrQuit(a.Get<Mle::Mle>().IsRouter() && otThreadGetRloc16(&a.GetInstance()) == ra &&
                                  otThreadGetPartitionId(&a.GetInstance()) == partition);
    };
    const bool withdrawn = !strcmp(mode, "forward") || !strcmp(mode, "combined");
    const bool ingress = !strcmp(mode, "ingress");
    const bool silent = !strcmp(mode, "silent");
    const bool partial = !strcmp(mode, "partial");
    std::vector<Trial> history;
    if (monitor) x.history = y.history = &history;
    // Freeze each measured outcome at 500 ms. In monitor runs retain
    // each slot for separate validation of delayed requests and replies.
    const unsigned phase = schedule.phase;
    const bool lan = hostPath || !strncmp(policy, "lan-", 4);
    const bool oneHz = hostPath && hostPath->oneHz;
    if (oneHz) VerifyOrQuit(schedule.follow && schedule.pauseChecks);
    auto advanceTick = [&](unsigned checkId) {
        if (checkId)
        {
            sim.AdvanceTime(phase);
            checks->Send(checkId / 2, checkId % 2);
            if (oneHz)
                printf("peer_dispatch %u %u %llu\n", checkId / 2, checkId % 2,
                       static_cast<unsigned long long>(ReturnWire::Clock() - hostPath->cutUs));
        }
        sim.AdvanceTime(500 - (checkId ? phase : 0));
    };
    x.highChecks = y.highChecks = !strcmp(policy, "lan-high");
    const bool adaptive = !strcmp(policy, "follow-small") || !strcmp(policy, "lan-small");
    CutWire cut{{}, x, hostPath, healthy};
    lab_admit_trace admissions{};
    uint64_t expected[2]{};
    auto probe = [&](unsigned index, bool down, bool viaA, bool measuring = false, unsigned checkId = 0,
                     bool small = false) {
        Trial &t = left[index].trial;
        t.bytes = small ? 56 : 1280;
        t.seq = ++seq;
        t.sendToLan = lan && measuring;
        if (healthy && !stop && measuring && seq == 5)
        {
            lab_return_trace trace{};
            trace.start = true;
            memcpy(trace.host, t.host.mFields.m8, 16);
            memcpy(trace.peer, t.dst.mFields.m8, 16);
            discovered_a.set_time(Now());
            discovered_a.return_control(&trace);
            VerifyOrQuit(trace.ok && index == unsigned(!xFirst));
            printf("return_trace=armed\n");
        }
        // Match the post-egress losses with a real forwarding withdrawal
        // on A. Keep its radio, Thread publication and Ethernet link up.
        if (outage && measuring && seq == 7)
        {
            if (stop)
            {
                // Pin only the first peer in this order. The other three
                // refusals must not appear in the firmware trace.
                lab_drop_trace drop{};
                drop.start = true;
                memcpy(drop.host, t.host.mFields.m8, 16);
                memcpy(drop.peer, t.dst.mFields.m8, 16);
                discovered_a.drop_control(&drop);
                VerifyOrQuit(drop.ok && index == unsigned(!xFirst));
                printf("drop_trace=armed\n");
                discovered_a.stop(Now());
            }
            else discovered_a.routes(nullptr, nullptr);
            x.stopped = y.stopped = Now();
            x.stoppedUs = y.stoppedUs = ReturnWire::Clock();
        }
        if (outage && measuring && seq == 14)
        {
            if (stop)
            {
                lab_drop_trace drop{};
                discovered_a.drop_control(&drop);
                const auto &first = history.at(6);
                // Host sys_now() is quantized to whole milliseconds.
                VerifyOrQuit(first.seq == 7 && first.stoppedUs % 1000 == 0 &&
                             drop.ok && !drop.conflict && drop.identifier == 123 && drop.payload == 1232 &&
                             drop.rejected == ((1ULL << 7) | (1ULL << 9) | (1ULL << 13)) &&
                             drop.first_seq == 7 && drop.first_us == (first.replyAt - first.stopped) * 1000u);
                printf("drop_trace=end id=%u payload=%u rejected=%016llx first_seq=%u first_us=%u conflict=%u\n",
                       drop.identifier, drop.payload, static_cast<unsigned long long>(drop.rejected),
                       drop.first_seq, drop.first_us, unsigned(drop.conflict));
                discovered_a.resume(x.host.mFields.m8, x.dst.mFields.m8, Now());
            }
            else discovered_a.routes(x.host.mFields.m8, x.dst.mFields.m8);
            x.stopped = y.stopped = 0;
            x.stoppedUs = y.stoppedUs = 0;
        }
        if (healthy && !stop && measuring && seq == 14)
        {
            // End after route restoration and before the next request.
            // Seq 11 never reached B. The other peer must remain invisible.
            lab_return_trace trace{};
            discovered_a.set_time(Now());
            discovered_a.return_control(&trace);
            const uint64_t seen = (1ULL << 5) | (1ULL << 7) | (1ULL << 9) | (1ULL << 13);
            const uint64_t forwarded = outage ? (1ULL << 5) : seen;
            VerifyOrQuit(trace.ok && !trace.conflict && trace.identifier == 123 && trace.payload == 1232 &&
                         trace.seen == seen && trace.admitted == forwarded && trace.accepted == forwarded &&
                         !trace.failed && trace.elapsed_us == 9000000);
            printf("return_trace=end id=%u payload=%u seen=%016llx admitted=%016llx accepted=%016llx "
                   "failed=%016llx elapsed_us=%u conflict=%u\n",
                   trace.identifier, trace.payload, static_cast<unsigned long long>(trace.seen),
                   static_cast<unsigned long long>(trace.admitted), static_cast<unsigned long long>(trace.accepted),
                   static_cast<unsigned long long>(trace.failed), trace.elapsed_us, unsigned(trace.conflict));
        }
        const bool unavailable = outage && measuring && seq >= 7 && seq <= 13;
        if (t.sendToLan)
        {
            VerifyOrQuit(seq <= 40);
            auto &f = cut.wire.frames[seq];
            cut.sizes[seq] = t.bytes;
            f.sent = ReturnWire::Clock();
            f.src = t.dst;
            f.drop = seq == 39 && !strcmp(policy, "lan-drop");
            // Never combine gateway withdrawal with a LAN reply drop.
            if (healthy && !outage) f.drop = (seq >= 7 && seq <= 10) || (loss && (seq == 12 || seq == 13));
            if (seq == 39 && !strcmp(policy, "lan-at")) f.targetUs = 500000;
            if (seq == 39 && !strcmp(policy, "lan-late")) f.targetUs = 500001;
        }
        VerifyOrQuit(seq <= 255);
        if (!down) otIp6SetReceiveCallback(&a.GetInstance(), Trial::Reply, &left[index]);
        otIp6SetReceiveCallback(live, checks ? PeerChecks::HostReceive : Trial::Reply, &right[index]);
        const unsigned before = expired(t);
        const bool fromHost = hostPath && measuring;
        if (fromHost)
        {
            hostPath->via = &right[index];
            hostPath->emitted = hostPath->selected = hostPath->admitted = false;
        }
        bool accepted = t.Send(viaA ? left[index] : right[index], fromHost);
        VerifyOrQuit(accepted == !(ingress && measuring));
        advanceTick(checkId);
        if (fromHost)
        {
            const bool gap = seq == hostPath->gapSeq;
            VerifyOrQuit(hostPath->emitted && hostPath->admitted == (hostPath->selected && !gap));
            accepted = hostPath->admitted;
            if (oneHz)
            {
                const auto elapsed = t.sentUs - hostPath->cutUs;
                VerifyOrQuit(elapsed == (seq - 5) * 1000000ULL + unsigned(hostPath->latePhase) * 500000ULL);
                // Derive the expected bitmap from host send time, not from
                // a successful return or the gateway's own admission result.
                if (elapsed >= hostPath->fallbackUs && !gap) expected[index] |= uint64_t{1} << seq;
                printf("host_send %u %u %llu\n", seq, index, static_cast<unsigned long long>(elapsed));
            }
            printf("host_route %u %u %u %u\n", seq, unsigned(hostPath->selected), unsigned(accepted),
                   accepted ? hostPath->measuredUs : 0);
            hostPath->via = nullptr;
        }
        stable();
        if (monitor)
        {
            history.push_back(t);
            t.seq = 256;
        }
        VerifyOrQuit(!accepted || down || t.reached);
        if (measuring || down)
        {
            if (!accepted) VerifyOrQuit(!t.reached && !t.delivered);
            else if (down) VerifyOrQuit(!t.delivered || t.returned == rb);
            else if (unavailable)
            {
                VerifyOrQuit(t.selected == ra && t.returned == ra && !t.delivered &&
                             t.replyUs > t.sentUs && t.replyUs <= t.sentUs + 500000);
                printf("host_reject %u %llu\n", seq, static_cast<unsigned long long>(t.replyUs - t.stoppedUs));
            }
            else if ((silent || (partial && !index)) && measuring)
                VerifyOrQuit(!t.delivered && t.returned == 0xffff);
            else if (withdrawn && t.selected == ra)
                VerifyOrQuit(!t.delivered && t.returned == ra);
            else VerifyOrQuit(t.delivered && t.returned == t.selected);
            VerifyOrQuit(!t.reached || t.selected == ra || t.selected == rb);
            if (adaptive) printf("cut_size %u %u\n", seq, t.bytes);
            printf("cut_probe %u %u %u %u %u\n", seq, index, t.reached ? unsigned(t.selected == rb) : 2u,
                   expired(t) - before,
                   t.delivered ? t.replyAt - t.sentAt : 0);
        }
        else
        {
            t.CheckPreference(otThreadGetRloc16(&a.GetInstance()), OT_ROUTE_PREFERENCE_MED);
            t.CheckPreference(rb, OT_ROUTE_PREFERENCE_LOW);
            VerifyOrQuit(t.delivered && t.returned == t.selected && t.selected == otThreadGetRloc16(&a.GetInstance()));
        }
        if (healthy && measuring)
        {
            // The simulated monitor has host feedback. Gateway output
            // alone cannot establish that the wired host got the reply.
            const auto &f = cut.wire.frames[seq];
            const bool emitted = accepted && !unavailable;
            VerifyOrQuit(!!f.emitted == emitted && !!f.received == (emitted && !f.drop));
            if (emitted)
            {
                VerifyOrQuit(t.returned == (cut.viaA[seq] ? ra : rb));
                if (seq <= 13) VerifyOrQuit(cut.viaA[seq]);
            }
            return accepted && !f.received;
        }
        return accepted && !t.delivered;
    };
    auto baseline = [&]() {
        for (bool viaA : {true, false})
            for (unsigned i : {0u, 1u}) probe(i ^ !xFirst, false, viaA);
    };
    baseline();
    if (lan)
    {
        if (hostPath)
            for (Node *node : {&b, &x.peer, &y.peer})
                node->mInfraIf.SetIp6Hook(CutIngress::Receive, hostPath);
        if (healthy) a.mInfraIf.SetIp6Hook(CutIngress::Receive, hostPath);
        x.lan.mInfraIf.SetEchoReplyHandler(ReturnWire::Receipt, &cut.wire);
        sim.SetInfraIfImpairmentHook(CutWire::Packet, &cut);
    }
    auto finishLan = [&]() {
        VerifyOrQuit(seq == (oneHz ? 22u : 40u));
        for (unsigned i = 5; i <= seq; ++i)
        {
            const auto &f = cut.wire.frames[i];
            VerifyOrQuit(f.sent && f.sent == history[i-1].sentUs && cut.sizes[i] == history[i-1].bytes);
            if (healthy)
            {
                // Record actual Thread arrival even if A refused forwarding.
                const auto router = history[i-1].returned;
                printf("host_return %u %c\n", i, router == ra ? 'A' : router == rb ? 'B' : '-');
            }
            printf("lan_result %u %u %llu %llu\n", i, cut.sizes[i],
                   static_cast<unsigned long long>(f.emitted ? f.emitted - f.sent : 0),
                   static_cast<unsigned long long>(f.received ? f.received - f.sent : 0));
        }
        x.lan.mInfraIf.SetEchoReplyHandler(nullptr, nullptr);
        if (hostPath)
            for (Node *node : {&b, &x.peer, &y.peer}) node->mInfraIf.SetIp6Hook(nullptr);
        if (healthy) a.mInfraIf.SetIp6Hook(nullptr);
        sim.SetInfraIfImpairmentHook(nullptr);
    };
    otOperationalDatasetTlvs saved{}, restored{};
    SuccessOrQuit(otDatasetGetActiveTlvs(&a.GetInstance(), &saved));
    const bool observe = !strcmp(mode, "observe");
    const bool down = !monitor || observe || !strcmp(mode, "detect");
    const auto target = *otThreadGetMeshLocalEid(&a.GetInstance());
    const auto echo = otIcmp6GetEchoMode(&a.GetInstance());
    if (monitor)
    {
        MeshPing warm;
        warm.Start(b, target);
        sim.AdvanceTime(1500);
        warm.Check();
    }
    if (down || healthy)
    {
        if (hostPath)
        {
            const auto now = ReturnWire::Clock();
            hostPath->cutUs = now;
            if (oneHz)
            {
                admissions.start = true;
                memcpy(admissions.host, &x.host, 16);
                memcpy(admissions.peer[0], &x.dst, 16);
                memcpy(admissions.peer[1], &y.dst, 16);
                discovered_b.admit_control(&admissions, Now());
                VerifyOrQuit(admissions.ok && !admissions.conflict);
            }
            VerifyOrQuit(hostPath->expires[0] > now && hostPath->expires[1] > now);
            printf("host_routes %u %u\n", unsigned((hostPath->expires[0] - now) / 1000),
                   unsigned((hostPath->expires[1] - now) / 1000));
        }
        if (down)
        {
            discovered_a.routes(nullptr, nullptr);
            a.SetPowered(false);
        }
    }
    if (withdrawn)
    {
        discovered_a.routes(nullptr, nullptr);
        x.stopped = y.stopped = Now();
        x.stoppedUs = y.stoppedUs = sim.GetNowMicro64();
    }
    if (monitor)
    {
        if (ingress) discovered_b.routes(nullptr, nullptr);
        const auto xEcho = otIcmp6GetEchoMode(&x.peer.GetInstance());
        const auto yEcho = otIcmp6GetEchoMode(&y.peer.GetInstance());
        if (silent || partial) otIcmp6SetEchoMode(&x.peer.GetInstance(), OT_ICMP6_ECHO_HANDLER_DISABLED);
        if (silent) otIcmp6SetEchoMode(&y.peer.GetInstance(), OT_ICMP6_ECHO_HANDLER_DISABLED);
        // Keep the 1.5 s heartbeat, peer checks and fade on the same
        // 500 ms grid even when the host emits only every other tick.
        auto sends = [&](unsigned tick) { return !oneHz || tick % 2 == unsigned(hostPath->latePhase); };
        auto wiredPeer = [&](unsigned tick) {
            const unsigned index = !oneHz ? tick : hostPath->singlePeer ? 0 : tick / 2;
            return (index % 2) ^ unsigned(!xFirst);
        };
        auto idleTick = [&](unsigned checkId) {
            advanceTick(checkId);
            stable();
        };
        unsigned misses = 0;
        unsigned lost[2]{};
        bool high = false;
        const bool prompt = !strcmp(policy, "prompt-first");
        const bool early = phase || schedule.opposite || !strcmp(policy, "early-first");
        const bool retry = prompt || early || !strcmp(policy, "retry-first");
        const bool heartbeatOnly = !strcmp(policy, "heartbeat-only");
        const bool fadeFirst = retry || heartbeatOnly || !strcmp(policy, "miss-first");
        const bool extend = !strcmp(policy, "follow-extend");
        const unsigned rounds = retry || heartbeatOnly ? 8 : 4;
        unsigned round = 0;
        for (; round < rounds || (extend && !high && round < 12); ++round)
        {
            const bool suppress = (healthy && (round == 4 || round == 5)) ||
                                  (!strcmp(mode, "isolated") && round % 2 == 0) ||
                                  ((!strcmp(mode, "burst") || partial || silent || ingress) && round < 2) ||
                                  !strcmp(mode, "combined");
            if (suppress) otIcmp6SetEchoMode(&a.GetInstance(), OT_ICMP6_ECHO_HANDLER_DISABLED);
            MeshPing ping;
            ping.Start(b, target);
            // Keep the initial impaired pair. At 1 Hz no later round
            // can qualify unless both peers already have two misses.
            const bool ready = !schedule.gated || round == 1 || (lost[0] >= 2 && lost[1] >= 2);
            for (unsigned i = 0; i < 3; ++i)
            {
                const unsigned tick = round * 3 + i;
                // The check order is independent of the host traffic phase.
                const unsigned peer = (tick % 2) ^ !xFirst;
                const bool advance = early && round > 1 && !high;
                const bool check = checks && ready && !(schedule.pauseChecks && high) &&
                                   (!heartbeatOnly || round < 4) && (advance ? i < 2 : i > 0) &&
                                   (round % 2 || ((prompt || early) && round && !high));
                const bool impair = !healthy && fadeFirst && round == 1 && i == 1;
                PeerFade fade{(mirror ? y : x).peer.GetId(), b.GetId()};
                if (impair) sim.SetRadioImpairmentHook(PeerFade::Drop, &fade);
                const bool stagger = check && advance && phase;
                // The first pair always checks the impaired endpoint first.
                const unsigned regular = (i ? i - 1 : 0) ^ unsigned(mirror);
                const unsigned targetPeer = !advance ? regular : schedule.opposite ? peer ^ 1u : i ^ unsigned(mirror);
                const unsigned checkId = stagger ? 2 * round + targetPeer : 0;
                if (check && !stagger) checks->Send(round, targetPeer, advance && !strcmp(policy, "lan-high"));
                if (sends(tick))
                {
                    const unsigned index = wiredPeer(tick);
                    const bool missed = probe(index, down, false, true, checkId,
                                              adaptive && round >= 2 && !high);
                    // A scheduled-slot observer resets on the missing ingress.
                    // An admission-only observer sees no event for that slot.
                    if (!(oneHz && hostPath->keepGap && !hostPath->admitted))
                        lost[index] = missed ? lost[index] + 1 : 0;
                }
                else idleTick(checkId);
                if (impair)
                {
                    sim.SetRadioImpairmentHook(nullptr);
                    VerifyOrQuit(fade.hits);
                    printf("peer_fade %u %u %u\n", round, targetPeer, fade.hits);
                }
            }
            if (suppress) otIcmp6SetEchoMode(&a.GetInstance(), echo);
            VerifyOrQuit(ping.completed == 1 && ping.received == ping.callbacks && ping.received <= 1);
            if (healthy) VerifyOrQuit(ping.received == unsigned(!suppress));
            misses = ping.received ? 0 : misses + 1;
            // Count missing host receipts only after confirmed B ingress.
            // Once promoted, successful B traffic cannot establish A's recovery.
            const bool corroborated = lost[0] >= 3 && lost[1] >= 3;
            const unsigned replies = checks ? (checks->received >> (round * 2)) & 3 : 0;
            if (schedule.follow)
                printf("peer_sent %u %u\n", round, (checks->sent >> (round * 2)) & 3);
            // Allow longer for wired-only loss while A still answers.
            const bool sustained = lost[0] >= 6 && lost[1] >= 6;
            const bool promote = checks ? high || (replies == 3 && corroborated && (misses >= 2 || sustained))
                                        : !observe && misses >= 2 && (!witness || high || corroborated);
            if (witness) printf("witness %u %u %u %u\n", round, lost[0], lost[1], replies);
            if (high != promote)
            {
                if (healthy) VerifyOrQuit(loss && hostPath->keepGap && round == 5);
                high = promote;
                otBorderRoutingSetRoutePreference(live, high ? OT_ROUTE_PREFERENCE_HIGH : OT_ROUTE_PREFERENCE_LOW);
            }
            printf("monitor %u %u %u\n", round, ping.received, unsigned(high));
        }
        // Maintain the wired grid when checks end. Only the extended
        // control can still promote after the first 12 seconds.
        const unsigned slots = schedule.follow ? 36 : 24;
        for (unsigned i = 3 * round; i < slots; ++i)
        {
            if (sends(i)) probe(wiredPeer(i), down, false, true);
            else idleTick(0);
        }
        if (oneHz)
        {
            VerifyOrQuit(seq == 22 && ReturnWire::Clock() - hostPath->cutUs == 18000000ULL);
            if (hostPath->singlePeer) VerifyOrQuit(!high && !lost[unsigned(xFirst)]);
            admissions = {};
            discovered_b.admit_control(&admissions, Now());
            VerifyOrQuit(admissions.ok && !admissions.conflict && admissions.elapsed_us == 18000000);
            for (unsigned i : {0u, 1u})
            {
                VerifyOrQuit(admissions.admitted[i] == expected[i] &&
                             admissions.identifier[i] == (expected[i] ? 123u : 0u) &&
                             admissions.payload[i] == (expected[i] ? 1232u : 0u));
            }
            printf("host_admit x=%016llx y=%016llx elapsed_us=%u\n",
                   static_cast<unsigned long long>(admissions.admitted[0]),
                   static_cast<unsigned long long>(admissions.admitted[1]), admissions.elapsed_us);
        }
        if (!down)
        {
            if (healthy) finishLan();
            if (ingress) discovered_b.routes(x.host.mFields.m8, x.dst.mFields.m8);
            if (silent || partial) otIcmp6SetEchoMode(&x.peer.GetInstance(), xEcho);
            if (silent) otIcmp6SetEchoMode(&y.peer.GetInstance(), yEcho);
            if (withdrawn)
            {
                discovered_a.routes(x.host.mFields.m8, x.dst.mFields.m8);
                x.stopped = y.stopped = 0;
            }
            if (fault)
            {
                VerifyOrQuit(high && withdrawn && seq == 28);
                MeshRestore(sim, left, right, seq, fault, policy, xFirst);
                high = false;
            }
            if (high)
            {
                VerifyOrQuit(withdrawn || healthy);
                otBorderRoutingSetRoutePreference(live, OT_ROUTE_PREFERENCE_LOW);
                sim.AdvanceTime(30000);
            }
            baseline();
            printf("monitor_healthy %u\n", seq);
            return 0;
        }
    }
    else
    {
        if (!strcmp(mode, "promote")) otBorderRoutingSetRoutePreference(live, OT_ROUTE_PREFERENCE_HIGH);
        if (!strcmp(mode, "medium")) otBorderRoutingSetRoutePreference(live, OT_ROUTE_PREFERENCE_MED);
        if (quiet) sim.AdvanceTime(5000);
        for (unsigned i = 0; i < 120; ++i) probe((i % 2) ^ !xFirst, true, false);
    }

    // Reject unmatched traffic during reboot.
    if (lan) finishLan();
    x.seq = y.seq = 256;
    const unsigned power = Now();
    a.SetPowered(true);
    auto *ot = &a.GetInstance();
    // Nexus resets the host callback on power-up. Route any delayed
    // echo through the same sequence checks before re-enabling Thread.
    // Attribute rejection only while A's lwIP routes are withdrawn.
    for (Trial &t : history)
    {
        t.stopped = power;
        t.stoppedUs = sim.GetNowMicro64();
    }
    if (monitor) otIp6SetReceiveCallback(ot, Trial::Reply, &left[0]);
    SuccessOrQuit(otDatasetGetActiveTlvs(ot, &restored));
    VerifyOrQuit(saved.mLength && saved.mLength == restored.mLength &&
                 !memcmp(saved.mTlvs, restored.mTlvs, saved.mLength));
    SuccessOrQuit(otIp6SetEnabled(ot, true));
    SuccessOrQuit(otThreadSetEnabled(ot, true));
    unsigned ready = 0;
    while (!ready || Now() - ready < 3000)
    {
        VerifyOrQuit(Now() - power < 210000);
        sim.AdvanceTime(100);
        stable();
        otRouterInfo neighbor{};
        if (a.Get<Mle::Mle>().IsRouter() && otThreadGetPartitionId(ot) == partition &&
            otThreadGetRouterInfo(ot, rb, &neighbor) == OT_ERROR_NONE && neighbor.mLinkEstablished &&
            neighbor.mLinkQualityIn && neighbor.mLinkQualityOut)
        {
            if (!ready) ready = Now();
        }
        else ready = 0;
    }
    SuccessOrQuit(otBorderRoutingInit(ot, 1, true));
    SuccessOrQuit(otBorderRoutingSetOmrConfig(ot, OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM, &x.omr,
                                             OT_ROUTE_PREFERENCE_LOW));
    SuccessOrQuit(otBorderRoutingSetEnabled(ot, true));
    sim.AdvanceTime(60000);
    Ip6::Prefix link, favored;
    otRoutePreference preference;
    VerifyOrQuit(otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING);
    SuccessOrQuit(otBorderRoutingGetFavoredOmrPrefix(ot, &favored, &preference));
    VerifyOrQuit(favored == x.omr);
    SuccessOrQuit(otBorderRoutingGetFavoredOnLinkPrefix(ot, &link));
    auto *host = x.lan.mInfraIf.FindAddress(link);
    VerifyOrQuit(host && *host == x.host);
    for (Trial &t : history) t.stopped = 0;
    discovered_a.routes(x.host.mFields.m8, x.dst.mFields.m8);
    otBorderRoutingSetRoutePreference(live, OT_ROUTE_PREFERENCE_LOW);
    sim.AdvanceTime(30000);
    baseline();
    for (const Trial &t : history)
    {
        if (!t.delivered && t.returned != 0xffff)
        {
            VerifyOrQuit(t.returned != rb && t.replyAt >= power);
            printf("offline %u %u\n", t.seq, t.replyAt - power);
        }
        // Round up only for reporting. A request at 500.1 ms must
        // remain outside the slot even though Now() truncates it.
        const auto elapsed = [&](uint64_t us) { return unsigned((us - t.sentUs + 999) / 1000); };
        const unsigned request = t.reached ? elapsed(t.peerUs) : 0;
        const unsigned reply = t.delivered ? elapsed(t.replyUs) : 0;
        if (request > 500 || reply > 500)
        {
            VerifyOrQuit(!t.delivered || t.returned == rb);
            printf("late %u %u %u\n", t.seq, request, reply);
        }
    }
    printf("cut_restored %u %u\n", seq, ready - power);
    return 0;
}
