// One live Thread partition for five commands from the Matter.js controller.
#pragma once
extern "C" {
void mlr_set_group(const uint8_t addr[16]);
void mlr_matter_start(otInstance *, const uint8_t host[16]);
void mlr_matter_off(void);
void mlr_matter_send(otInstance *, const uint8_t host[16], const uint8_t *, unsigned, bool);
}

struct MatterReceiver {
    otUdpSocket socket{};
    uint8_t bytes[1232];
    unsigned length = 0, hops;
    void Open(Node &node, unsigned distance)
    {
        hops = distance;
        otSockAddr addr{};
        addr.mPort = 5540;
        auto receive = [](void *context, otMessage *message, const otMessageInfo *info) {
            auto &rx = *static_cast<MatterReceiver *>(context);
            VerifyOrQuit(!rx.length && !info->mIsHostInterface && info->mSockPort == 5540 &&
                         info->mPeerPort == 5550 && otIp6IsAddressEqual(&info->mPeerAddr, &host) &&
                         otIp6IsAddressEqual(&info->mSockAddr, &group));
            VerifyOrQuit(info->mHopLimit == 64 - rx.hops);
            auto offset = otMessageGetOffset(message);
            rx.length = otMessageGetLength(message) - offset;
            VerifyOrQuit(rx.length && rx.length <= sizeof(rx.bytes));
            VerifyOrQuit(otMessageRead(message, offset, rx.bytes, rx.length) == rx.length);
        };
        SuccessOrQuit(otUdpOpen(&node.GetInstance(), &socket, receive, this));
        SuccessOrQuit(otUdpBind(&node.GetInstance(), &socket, &addr, OT_NETIF_THREAD_INTERNAL));
    }
    void Report(const uint8_t *expected, unsigned len)
    {
        VerifyOrQuit(length == len && !memcmp(bytes, expected, len));
        if (!length) printf("-");
        for (unsigned i = 0; i < length; ++i) printf("%02x", bytes[i]);
        length = 0;
    }
};

static int MatterMlr(const char *address, bool outage)
{
    SuccessOrQuit(group.FromString(address));
    SuccessOrQuit(host.FromString("fd5a:33b4:1701:1::2"));
    mlr_set_group(group.mFields.m8);
    Core sim;
    Node &br = sim.CreateNode(), &peer = sim.CreateNode(), &sleepy = sim.CreateNode();
    Node &original = sim.CreateNode(), &wired = sim.CreateNode();
    sim.AdvanceTime(0);
    AllowLinkBetween(br, peer);
    AllowLinkBetween(br, original);
    AllowLinkBetween(peer, original);
    AllowLinkBetween(peer, sleepy);
    wired.mInfraIf.AddAddress(host);
    br.Form();
    sim.AdvanceTime(15000);
    VerifyOrQuit(br.Get<Mle::Mle>().IsLeader());
    auto *instance = &br.GetInstance();
    const auto partition = otThreadGetPartitionId(instance);
    mlr_set_owner(instance);
    SuccessOrQuit(otSetStateChangedCallback(instance, [](otChangedFlags flags, void *context) {
        if (flags & OT_CHANGED_THREAD_BACKBONE_ROUTER_STATE)
            lab_btmf_role_changed(static_cast<otInstance *>(context));
    }, instance));
    for (Node *node : {&peer, &original}) {
        node->Join(br, Node::kAsFtd);
        sim.AdvanceTime(200000);
        VerifyOrQuit(node->Get<Mle::Mle>().IsRouter());
    }
    original.Get<BorderRouter::InfraIf>().Init(1, true);
    for (Node *node : {&br, &original}) {
        auto &bbr = node->Get<BackboneRouter::Local>();
        BackboneRouter::Config cfg;
        bbr.GetConfig(cfg);
        cfg.mMlrTimeout = 300;
        SuccessOrQuit(bbr.SetConfig(cfg));
        bbr.SetRegistrationJitter(1);
    }
    original.Get<BackboneRouter::Local>().SetEnabled(true);
    sim.AdvanceTime(10000);
    VerifyOrQuit(original.Get<BackboneRouter::Local>().IsPrimary());
    mlr_matter_start(instance, host.mFields.m8);
    auto advance = [&](unsigned ms) {
        for (unsigned i = 0; i < ms; i += 100) {
            sim.AdvanceTime(100);
            mlr_step(instance, 100);
            VerifyOrQuit(br.Get<Mle::Mle>().IsLeader() && otThreadGetPartitionId(instance) == partition);
        }
    };
    sleepy.Join(peer, Node::kAsSed);
    SuccessOrQuit(sleepy.Get<DataPollSender>().SetExternalPollPeriod(5000));
    advance(20000);
    VerifyOrQuit(otBackboneRouterGetState(instance) == OT_BACKBONE_ROUTER_STATE_SECONDARY);
    MatterReceiver awakeRx, sleepyRx;
    awakeRx.Open(peer, 1);
    sleepyRx.Open(sleepy, 2);
    unsigned cutTime = 0;
    bool renewed = false;
    uint8_t dropped[1232];
    unsigned droppedLen = 0;
    auto ensureGrant = [&](unsigned elapsed, const uint8_t *probe, unsigned len) {
        // A consumed standby permission expires 300 s after reservation.
        bool expired = !renewed && elapsed >= 298000;
        VerifyOrQuit(mlr_active() == !expired && mlr_joined() == !expired);
        if (expired) {
            mlr_matter_send(instance, host.mFields.m8, probe, len, false);
            mlr_auto_arm(host.mFields.m8);
            renewed = true;
        }
        VerifyOrQuit(mlr_active() && mlr_joined());
        return expired;
    };
    auto takeover = [&]() {
        unsigned elapsed = 20000;
        while (elapsed < 420000) {
            VerifyOrQuit(!original.IsPowered());
            if (Remaining(instance) && mlr_reports() && (elapsed >= 298000 || mlr_joined())) break;
            advance(100);
            elapsed += 100;
        }
        VerifyOrQuit(elapsed < 420000 && br.Get<BackboneRouter::Local>().IsPrimary());
        // After expiry the lack of a join cannot tell us when the listener
        // snapshot reached the worker. Allow one full snapshot period.
        if (elapsed >= 298000) {
            advance(1000);
            elapsed += 1000;
        }
        VerifyOrQuit(sim.GetNow().GetValue() - cutTime == elapsed);
        VerifyOrQuit(!awakeRx.length && !sleepyRx.length);
        if (outage) {
            // Only release the controller after the survivor has permission.
            // Use a separate negative probe before any required regrant.
            const uint8_t probe[] = {0x01};
            ensureGrant(elapsed, probe, sizeof(probe));
        }
        printf("takeover ms=%u\n", elapsed);
        if (outage) fflush(stdout);
    };
    const unsigned masks[] = {1, 3, 0, 3, 2};
    for (unsigned step = 0; step < 5; ++step) {
        // In outage mode the controller waits for the listener before
        // creating the retry. Keep the original read-first protocol otherwise.
        if (outage && step == 3) takeover();
        char line[2470];
        VerifyOrQuit(fgets(line, sizeof(line), stdin) && line[0] == '0' + masks[step] && line[1] == ' ');
        char *hex = line + 2;
        unsigned digits = strspn(hex, "0123456789abcdef");
        VerifyOrQuit(digits && !(digits % 2) && digits <= 2464 && !strcmp(hex + digits, "\n"));
        uint8_t data[1232];
        unsigned len = digits / 2;
        for (unsigned i = 0; i < len; ++i) {
            char pair[] = {hex[2*i], hex[2*i+1], 0};
            data[i] = strtoul(pair, nullptr, 16);
        }
        if (step < 2) {
            auto &member = step ? sleepy : peer;
            SuccessOrQuit(otIp6SubscribeMulticastAddress(&member.GetInstance(), &group));
            advance(20000);
            VerifyOrQuit(original.Get<BackboneRouter::Local>().IsPrimary() &&
                         Remaining(&original.GetInstance()) && !Remaining(instance) && !mlr_active());
        }
        if (step == 2) {
            if (outage) {
                droppedLen = len;
                memcpy(dropped, data, len);
            }
            mlr_standby(instance, host.mFields.m8);
            advance(2000);
            cutTime = sim.GetNow().GetValue();
            original.SetPowered(false);
            VerifyOrQuit(!mlr_joined() && !mlr_active());
        }
        if (step == 3) {
            if (outage) {
                VerifyOrQuit(droppedLen && (len != droppedLen || memcmp(data, dropped, len) != 0));
            } else {
                takeover();
            }
        }
        if (step == 4) {
            // Restore the original gateway with its retained network settings.
            original.SetPowered(true);
            auto *restored = &original.GetInstance();
            SuccessOrQuit(otIp6SetEnabled(restored, true));
            SuccessOrQuit(otThreadSetEnabled(restored, true));
            unsigned reboot = 0;
            while (!original.Get<Mle::Mle>().IsRouter() && reboot < 200000) {
                advance(100);
                reboot += 100;
                VerifyOrQuit(br.Get<BackboneRouter::Local>().IsPrimary());
            }
            VerifyOrQuit(original.Get<Mle::Mle>().IsRouter() && otThreadGetPartitionId(restored) == partition);
            original.Get<BorderRouter::InfraIf>().Init(1, true);
            auto &returning = original.Get<BackboneRouter::Local>();
            returning.SetRegistrationJitter(1);
            returning.SetEnabled(true);
            SuccessOrQuit(otIp6UnsubscribeMulticastAddress(&peer.GetInstance(), &group));
            advance(10000);
            VerifyOrQuit(otBackboneRouterGetState(restored) == OT_BACKBONE_ROUTER_STATE_SECONDARY &&
                         !Remaining(restored) && br.Get<BackboneRouter::Local>().IsPrimary() && Remaining(instance));
            printf("restored ms=%u\n", reboot);
        }
        if (step >= 3) {
            unsigned elapsed = sim.GetNow().GetValue() - cutTime;
            bool expired = (outage && step == 3) ? renewed : ensureGrant(elapsed, data, len);
            printf("permission step=%u elapsed=%u rearm=%u\n", step, elapsed, expired);
        }
        VerifyOrQuit(sleepy.Get<Mle::Mle>().IsChild() && !otThreadGetLinkMode(&sleepy.GetInstance()).mRxOnWhenIdle);
        VerifyOrQuit(peer.Get<ChildTable>().HasSleepyChildWithAddress(group) == (step != 0));
        VerifyOrQuit(!awakeRx.length && !sleepyRx.length);
        const auto polls = sleepy.Get<Mac::Mac>().GetCounters().mTxDataPoll;
        if (step < 2) {
            auto *msg = wired.Get<Ip6::Ip6>().NewMessage();
            VerifyOrQuit(msg);
            SuccessOrQuit(msg->AppendBytes(data, len));
            wired.mInfraIf.SendUdp(host, group, 5550, 5540, *msg);
        } else {
            if (step > 2) VerifyOrQuit(mlr_active() && mlr_joined());
            mlr_matter_send(instance, host.mFields.m8, data, len, step > 2);
        }
        unsigned delivered = 0;
        for (unsigned ms = 100; ms <= 20000; ms += 100) {
            advance(100);
            unsigned actual = (awakeRx.length ? 1 : 0) | (sleepyRx.length ? 2 : 0);
            VerifyOrQuit(!(actual & ~masks[step]));
            if (actual && actual == masks[step] && !delivered) {
                delivered = ms;
                if (actual & 2) VerifyOrQuit(sleepy.Get<Mac::Mac>().GetCounters().mTxDataPoll > polls);
            }
        }
        VerifyOrQuit((delivered != 0) == (masks[step] != 0));
        printf("MATTER %u ", masks[step]);
        awakeRx.Report(data, masks[step] & 1 ? len : 0);
        printf(" ");
        sleepyRx.Report(data, masks[step] & 2 ? len : 0);
        printf(" %u %u\n", sleepy.Get<Mac::Mac>().GetCounters().mTxDataPoll - polls, delivered);
        fflush(stdout);
    }
    mlr_matter_off();
    SuccessOrQuit(otUdpClose(&peer.GetInstance(), &awakeRx.socket));
    SuccessOrQuit(otUdpClose(&sleepy.GetInstance(), &sleepyRx.socket));
    puts("PASS  multicast payloads crossed MPL and sleepy polling");
    return 0;
}
