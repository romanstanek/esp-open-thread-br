// A successful retry can overtake a delayed frame on the same secured
// radio link. Unlike Boundary, the newer frame advances the receiver's
// counter. Record RX security errors separately from ICMP absence.
#include <openthread/link.h>

static bool Reorder(Core &sim, Node &from, Node &to, const lab_echo_metrics &source,
                    const lab_echo_metrics &dest, bool delayRequest)
{
    const uint32_t requests = dest.requests, replies = source.replies;
    const uint16_t first = from.Get<Ip6::Icmp>().GetEchoSequence();
    const uint16_t second = static_cast<uint16_t>(first + 1);
    auto &rx = delayRequest ? to : from;
    auto errors = [&]() { return otLinkGetCounters(&rx.GetInstance())->mRxErrSec; };
    const auto baseline = errors();
    LinkFault link{delayRequest ? from.GetId() : to.GetId(), rx.GetId(), true, 0};
    PingResult old{}, retry{};
    auto config = PingConfig(to, old);
    sim.SetRadioImpairmentHook(LinkFault::Apply, &link);
    SuccessOrQuit(otPingSenderPing(&from.GetInstance(), &config));
    sim.AdvanceTime(1050);
    sim.SetRadioImpairmentHook(nullptr);
    VerifyOrQuit(link.hits && old.completed == 1 && !old.callbacks && !old.received);
    VerifyOrQuit(dest.requests - requests == unsigned(!delayRequest) && source.replies == replies);
    if (!delayRequest) VerifyOrQuit(dest.history.req[requests % LAB_ECHO_DEPTH] == first);

    const uint32_t start = otPlatAlarmMilliGetNow();
    config.mCallbackContext = &retry;
    SuccessOrQuit(otPingSenderPing(&from.GetInstance(), &config));
    sim.AdvanceTime(100);
    VerifyOrQuit(errors() == baseline && retry.completed == 1 && retry.callbacks == 1 &&
                 retry.received == 1 && retry.seq == second && retry.rtt < 100);
    const unsigned req = (requests + unsigned(!delayRequest)) % LAB_ECHO_DEPTH;
    const unsigned rep = replies % LAB_ECHO_DEPTH;
    VerifyOrQuit(dest.history.req[req] == second && source.history.reply[rep] == second &&
                 dest.history.req_ms[req] - start <= retry.rtt && source.history.reply_ms[rep] - start == retry.rtt);

    // Pass both the delayed frame's release and the retry's timeout.
    sim.AdvanceTime(1000);
    const unsigned securityErrors = errors() - baseline;
    VerifyOrQuit(dest.requests - requests == (delayRequest ? 1u : 2u) && source.replies - replies == 1);
    VerifyOrQuit(!old.callbacks && !old.received && retry.callbacks == 1 && retry.received == 1);
    printf("reorder delayed=%s rx_security_errors=%u retry_seq=%u\n", delayRequest ? "request" : "reply",
           securityErrors, unsigned(second));
    return securityErrors != 0;
}
