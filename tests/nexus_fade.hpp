// Included in the temporary mesh-load fixture by nexus_fade.py.
// A short unidirectional loss of ACK-requested data frames only.
// This is a synthetic link impairment, not a measured RF waveform.
struct NexusFade
{
    unsigned tx, rx, start, duration, hits = 0;
    bool reply, delay = false;
    unsigned expiredA, expiredB;

    static unsigned Expired(Node &node)
    {
        return otLinkGetCounters(&node.GetInstance())->mTxDirectMaxRetryExpiry;
    }

    static void Apply(const RadioPacketInfo &info, std::vector<uint8_t> &frame, PacketAction &action, void *context)
    {
        auto &fade = *static_cast<NexusFade *>(context);
        if (info.mTxNodeId == fade.tx && info.mRxNodeId == fade.rx && !info.mIsAck &&
            !frame.empty() && (frame[0] & 0x27) == 0x21 && Now() - fade.start < fade.duration)
        {
            ++fade.hits;
            if (fade.delay) action.mDelayUs = 1200000;
            else action.mDrop = true;
        }
    }

    void Start(Core &sim, Node &source, Node &dest, MeshPing &ping, unsigned round)
    {
        if (round == 1)
        {
            expiredB = Expired(source);
            expiredA = Expired(dest);
            reply = atoi(getenv("FADE_REPLY"));
            tx = (reply ? dest : source).GetId();
            rx = (reply ? source : dest).GetId();
            start = Now() + atoi(getenv("FADE_OFFSET"));
            duration = atoi(getenv("FADE_DURATION"));
            sim.SetRadioImpairmentHook(Apply, this);
        }
        ping.Start(source, dest);
    }

    void Check(Core &sim, const MeshPing &ping, unsigned round, Node &nodeA, Node &nodeB,
               const lab_echo_metrics &a,
               const lab_echo_metrics &b) const
    {
        if (!round)
        {
            ping.Check();
            VerifyOrQuit(a.requests == 1 && b.replies == 1);
            return;
        }
        sim.SetRadioImpairmentHook(nullptr);
        VerifyOrQuit(Now() - start >= duration && ping.completed == 1 &&
                     ping.received == ping.callbacks && ping.callbacks <= 1);
        // First probe always B -> A. An impaired reply still leaves a request on A.
        VerifyOrQuit(b.replies == 1 + ping.received && a.requests == (reply ? 2 : b.replies));
        const unsigned lostA = Expired(nodeA) - expiredA, lostB = Expired(nodeB) - expiredB;
        // A sends a reply only on receipt. B sends the original request.
        VerifyOrQuit(lostA == a.requests - b.replies && lostB == 2 - a.requests);
        printf("fade hits=%u success=%u rtt=%u request_a=%u reply_b=%u expired_a=%u expired_b=%u\n",
               hits, ping.received, ping.rtt, a.requests - 1, b.replies - 1, lostA, lostB);
    }
};
