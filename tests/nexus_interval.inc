// Included inside the disposable MeshLoad fixture, after send/check.
// Match the order within polls 276-277, with A as P4 and B as MP10.
{
    VerifyOrQuit(!aFirst && !strcmp(path, "same") && !strcmp(mode, "serial"));
    const unsigned fault = atoi(getenv("FAULT"));
    const unsigned offset = atoi(getenv("OFFSET"));
    const unsigned extra = atoi(getenv("EXTRA"));
    VerifyOrQuit(fault <= 8 && (offset == 0 || (offset == 70 && fault <= 5)));
    const bool silent = fault == 5; // Disable only automatic echo responses on B.
    const bool reply = fault == 2 || fault == 4;
    Node *nodes[] = {&a, &b, &x, &y};
    otIpCounters before[4];
    for (unsigned i = 0; i < 4; ++i) before[i] = *otThreadGetIp6Counters(&nodes[i]->GetInstance());
    NexusFade fade{};
    fade.tx = (reply ? b : a).GetId();
    fade.rx = (reply ? a : b).GetId();
    fade.duration = 300;
    fade.delay = fault == 3 || fault == 4;
    const unsigned expA = NexusFade::Expired(a), expB = NexusFade::Expired(b);
    unsigned received = 0;
    for (unsigned round = 0; round < 10; ++round)
    {
        const unsigned start = Now();
        VerifyOrQuit(first.Hop() == rb && second.Hop() == rb);
        for (unsigned i = 0; i < 4; ++i)
        {
            Trial &t = i < 2 ? first : second;
            send(i / 2, false, round * 4 + i, i / 2 == round % 2 ? 1280 : 56);
            if (i % 2)
                while (!t.delivered && Now() - t.sentAt < 1000) sim.AdvanceTime(1);
            else sim.AdvanceTime(1000);
            check(t);
        }
        MeshPing forward, reverse;
        forward.Start(b, a);
        sim.AdvanceTime(1300 + extra);
        forward.Check();
        if (round == 2 && fault && fault <= 4)
        {
            fade.start = Now() + offset;
            sim.SetRadioImpairmentHook(NexusFade::Apply, &fade);
        }
        if (round == 2)
        {
            intervalReply.receiver = &b.GetInstance();
            intervalReply.sequence = a.Get<Ip6::Icmp>().GetEchoSequence();
            intervalReply.fault = fault;
        }
        reverse.Start(a, b);
        if (round == 2 && silent)
        {
            auto *receiver = &b.GetInstance();
            const auto modeBefore = otIcmp6GetEchoMode(receiver);
            VerifyOrQuit(modeBefore == OT_ICMP6_ECHO_HANDLER_ALL || modeBefore == OT_ICMP6_ECHO_HANDLER_UNICAST_ONLY);
            if (offset) sim.AdvanceTime(offset);
            otIcmp6SetEchoMode(receiver, OT_ICMP6_ECHO_HANDLER_DISABLED);
            sim.AdvanceTime(fade.duration);
            VerifyOrQuit(bCounts.requests == round + 1 && aCounts.replies == round + unsigned(offset != 0));
            otIcmp6SetEchoMode(receiver, modeBefore);
            VerifyOrQuit(otIcmp6GetEchoMode(receiver) == modeBefore);
            sim.AdvanceTime(1300 - offset - fade.duration);
        }
        else sim.AdvanceTime(1300);
        sim.SetRadioImpairmentHook(nullptr);
        VerifyOrQuit(reverse.completed == 1 && reverse.received == reverse.callbacks && reverse.received <= 1);
        if (round != 2 || !fault || offset) reverse.Check();
        received += reverse.received;
        VerifyOrQuit(Now() - start < 30000);
        sim.AdvanceTime(30000 - (Now() - start));
        VerifyOrQuit(b.Get<Mle::Mle>().IsLeader() && a.Get<Mle::Mle>().IsRouter() &&
                     x.Get<Mle::Mle>().IsRouter() && y.Get<Mle::Mle>().IsRouter());
    }
    VerifyOrQuit(wired == 40 && aCounts.requests == 10 && bCounts.replies == 10);
    VerifyOrQuit(bCounts.requests <= LAB_ECHO_DEPTH && aCounts.replies <= LAB_ECHO_DEPTH);
    printf("history %u", unsigned(intervalReply.sequence));
    for (unsigned i = 0; i < bCounts.requests; ++i)
        printf(" req=%u,%u", unsigned(bCounts.history.req[i]), bCounts.history.req_ms[i]);
    for (unsigned i = 0; i < aCounts.replies; ++i)
        printf(" reply=%u,%u", unsigned(aCounts.history.reply[i]), aCounts.history.reply_ms[i]);
    printf("\n");
    printf("outcome %c\n", intervalReply.outcome ? intervalReply.outcome : '-');
    printf("submission %u %u %u %u %u %u\n", intervalReply.entered, intervalReply.allocations,
           intervalReply.failures, intervalReply.submitted, intervalReply.accepted, intervalReply.denied);
    printf("interval %u %u %u %u %u %u\n", fade.hits, received, bCounts.requests, aCounts.replies,
           NexusFade::Expired(a) - expA, NexusFade::Expired(b) - expB);
    for (unsigned i = 0; i < 4; ++i)
    {
        const auto &end = *otThreadGetIp6Counters(&nodes[i]->GetInstance());
        printf("delta %u %u %u %u %u\n", i, end.mTxSuccess - before[i].mTxSuccess,
               end.mTxFailure - before[i].mTxFailure, end.mRxSuccess - before[i].mRxSuccess,
               end.mRxFailure - before[i].mRxFailure);
    }
    return 0;
}
