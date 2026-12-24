// A publisher changes port and TXT while the original SRP server is offline.
// Compare against the same cut with the edit deferred until takeover.
static void PendingService(Core &sim, Node &peer, Node &first, Node &second, const Ip6::SockAddr &old,
                           const Ip6::SockAddr &replacement, Srp::Client::Service &service,
                           uint8_t &value, bool immediate)
{
    auto &client = peer.Get<Srp::Client>();
    auto selected = [&](const Ip6::SockAddr &server) {
        return client.IsRunning() && client.GetServerAddress() == server;
    };
    auto cold = [&](unsigned v) {
        return fresh.ptr && fresh.srv == Port(v) && fresh.txt == v && fresh.aaaa;
    };
    VerifyOrQuit(selected(old) && Live(first) && !Live(second) && Complete(1));
    auto grant = [](Node &node) {
        auto *h = otSrpServerGetNextHost(&node.GetInstance(), nullptr);
        auto *s = otSrpServerHostGetNextService(h, nullptr);
        otSrpServerLeaseInfo info{};
        otSrpServerServiceGetLeaseInfo(s, &info);
        VerifyOrQuit(info.mLease == 180000 && info.mRemainingLease && otSrpServerServiceGetTtl(s) == expectedTtl);
        return info.mKeyLease;
    };
    const auto keyLease = grant(first);
    first.SetPowered(false);
    if (immediate) UpdateService(client, service, value);
    VerifyOrQuit(selected(old) && Advertised(peer, old) && Complete(1));
    Node &observer = sim.CreateNode();
    sim.AdvanceTime(0);
    Observe(observer, true);

    // Send to both ports at the cut. Only the actual application port is
    // listening. The second datagram is a reachability control independent
    // of the observer's cached SRV result.
    otUdpSocket sender{}, listener{};
    otSockAddr local{};
    local.mPort = service.mPort;
    unsigned received = 0;
    auto receive = [](void *context, otMessage *message, const otMessageInfo *info) {
        uint8_t data;
        auto offset = otMessageGetOffset(message);
        VerifyOrQuit(otMessageGetLength(message) == offset + 1 &&
                     otMessageRead(message, offset, &data, 1) == 1);
        VerifyOrQuit((data == 1 || data == 2) && info->mSockPort == Port(data) &&
                     otIp6IsAddressEqual(&info->mSockAddr, &address) && !info->mIsHostInterface);
        auto &seen = *static_cast<unsigned *>(context);
        VerifyOrQuit(!seen);
        seen = data;
    };
    auto *ot = &second.GetInstance();
    SuccessOrQuit(otUdpOpen(&peer.GetInstance(), &listener, receive, &received));
    SuccessOrQuit(otUdpBind(&peer.GetInstance(), &listener, &local, OT_NETIF_THREAD_INTERNAL));
    SuccessOrQuit(otUdpOpen(ot, &sender, nullptr, nullptr));
    for (uint8_t v : {1, 2}) {
        otMessageInfo dest{};
        dest.mSockAddr = *otThreadGetMeshLocalEid(ot);
        dest.mPeerAddr = resolvedAddress;
        dest.mPeerPort = v == 1 ? srv : Port(2);
        auto *message = otUdpNewMessage(ot, nullptr);
        VerifyOrQuit(message);
        SuccessOrQuit(otMessageAppend(message, &v, 1));
        SuccessOrQuit(otUdpSend(ot, &sender, message, &dest));
    }

    unsigned removed = 0, switched = 0, committed = 0, warmAt = 0, coldAt = 0, done = 0;
    unsigned original = 0, missing = 0, mixed = 0, empty = 0;
    for (unsigned ms = 100; ms <= 600000; ms += 100) {
        sim.AdvanceTime(100);
        VerifyOrQuit(peer.Get<Mle::Mle>().IsLeader() && second.Get<Mle::Mle>().IsRouter() &&
                     Advertised(peer, replacement));
        if (ms == 3000) {
            VerifyOrQuit(received == (immediate ? 2u : 1u));
            SuccessOrQuit(otUdpClose(ot, &sender));
            SuccessOrQuit(otUdpClose(&peer.GetInstance(), &listener));
        }
        if (!removed && !Advertised(peer, old)) removed = ms;
        if (!switched && selected(replacement)) switched = ms;
        if (switched) VerifyOrQuit(selected(replacement));
        if (!warmAt) {
            if (Complete(2)) warmAt = ms;
            else if (Complete(1)) original += 100;
            else if (ptr && srv && txt && aaaa) mixed += 100;
            else {
                missing += 100;
                if (!ptr && !srv && !txt && !aaaa) empty += 100;
            }
        } else VerifyOrQuit(Complete(2));
        if (immediate) VerifyOrQuit((!fresh.srv || fresh.srv == Port(2)) && (!fresh.txt || fresh.txt == 2));
        if (!coldAt && cold(2)) coldAt = ms;
        if (coldAt) VerifyOrQuit(cold(2));
        if (!committed && Live(second, immediate ? 2 : 1)) {
            VerifyOrQuit(switched && grant(second) == keyLease);
            auto *h = otSrpServerGetNextHost(ot, nullptr);
            uint16_t len;
            const auto *data = otSrpServerServiceGetTxtData(otSrpServerHostGetNextService(h, nullptr), &len);
            VerifyOrQuit(len == 4 && !memcmp(data, "\003v=", 3) && data[3] == value);
            committed = ms;
        }
        if (!committed || service.GetState() != Srp::Client::kRegistered ||
            client.GetHostInfo().GetState() != Srp::Client::kRegistered) continue;
        if (value == '1') {
            UpdateService(client, service, value);
            continue;
        }
        if (warmAt && coldAt && Live(second, 2)) {
            done = ms;
            break;
        }
    }
    VerifyOrQuit(done >= 3000 && selected(replacement));
    VerifyOrQuit(grant(second) == keyLease);
    Deliver(sim, second, peer, 2);
    // Delivery advances three seconds without polling Network Data.
    // Reject cuts whose removal time would fall inside this blind interval.
    VerifyOrQuit(bool(removed) == !Advertised(peer, old));
    // Watch for at least 180 seconds. An early selection can precede
    // removal, so continue sampling for up to 420 seconds in that case.
    for (unsigned i = 0; i < 1800 || (!removed && i < 4200); ++i) {
        sim.AdvanceTime(100);
        if (!removed && !Advertised(peer, old)) removed = done + 3000 + (i + 1) * 100;
        VerifyOrQuit(Complete(2) && cold(2) && Live(second, 2) && selected(replacement));
    }
    VerifyOrQuit(removed && !Advertised(peer, old));
    SuccessOrQuit(client.RemoveHostAndServices(true));
    sim.AdvanceTime(15000);
    VerifyOrQuit(!Live(second) && !ptr && !srv && !txt && !aaaa &&
                 !fresh.ptr && !fresh.srv && !fresh.txt && !fresh.aaaa);
    printf("pending immediate=%u delivered=%u removed=%u selected=%u committed=%u warm=%u cold=%u done=%u "
           "original=%u missing=%u mixed=%u empty=%u ttl=%u key_ms=%u\n",
           immediate, received, removed, switched, committed, warmAt, coldAt, done, original, missing, mixed,
           empty, expectedTtl, unsigned(keyLease));
}
