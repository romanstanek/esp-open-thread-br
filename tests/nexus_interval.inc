// Included inside the disposable MeshLoad fixture, after send/check.
// Match the order within polls 276-277, with A as P4 and B as MP10.
{
    VerifyOrQuit(!aFirst && !strcmp(path, "same") && !strcmp(mode, "serial"));
    const unsigned fault = atoi(getenv("FAULT")); // clean, drop request/reply, delay request/reply
    const unsigned offset = atoi(getenv("OFFSET"));
    const unsigned extra = atoi(getenv("EXTRA"));
    const bool reply = fault == 2 || fault == 4;
    Node *nodes[] = {&a, &b, &x, &y};
    otIpCounters before[4];
    for (unsigned i = 0; i < 4; ++i) before[i] = *otThreadGetIp6Counters(&nodes[i]->GetInstance());
    NexusFade fade{};
    fade.tx = (reply ? b : a).GetId();
    fade.rx = (reply ? a : b).GetId();
    fade.duration = 300;
    fade.delay = fault >= 3;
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
        if (round == 2 && fault)
        {
            fade.start = Now() + offset;
            sim.SetRadioImpairmentHook(NexusFade::Apply, &fade);
        }
        reverse.Start(a, b);
        sim.AdvanceTime(1300);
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
