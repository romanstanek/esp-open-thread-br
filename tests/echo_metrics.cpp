// Exercise the firmware observer with the actual pinned ICMP dispatcher.
#include <cstring>
#include <openthread/ip6.h>
#include <openthread/ping_sender.h>
#include <openthread/platform/alarm-milli.h>
#include <openthread/trel.h>
#include <openthread/thread_ftd.h>
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"
#include "../main/echo_metrics.h"
#include "../main/echo_queue.h"

extern "C" int64_t esp_timer_get_time(void)
{
    return int64_t(otPlatAlarmMilliGetNow()) * 1000;
}
#include "esp_echo_queue.h"

using namespace ot;
using namespace ot::Nexus;

enum class Fault { None, Request, Reply, LateRequest, LateReply, Boundary };

struct LinkFault
{
    uint32_t tx, rx;
    bool delay;
    unsigned hits;
    uint32_t delayUs = 1200000;
    uint64_t firstDue = 0;
    otInstance *transmitter = nullptr;
    otDeviceRole firstRole = OT_DEVICE_ROLE_DISABLED;
    bool firstOnly = false;

    static void Apply(const RadioPacketInfo &info, std::vector<uint8_t> &frame, PacketAction &action, void *context)
    {
        auto &link = *static_cast<LinkFault *>(context);
        // ACK-requested data frames only. Count retries even in first-only mode.
        if (info.mIsAck || info.mTxNodeId != link.tx || info.mRxNodeId != link.rx ||
            frame.empty() || (frame[0] & 0x27) != 0x21) return;
        if (!link.hits) {
            link.firstDue = Core::Get().GetNowMicro64() + link.delayUs;
            if (link.transmitter) link.firstRole = otThreadGetDeviceRole(link.transmitter);
        }
        ++link.hits;
        if (link.firstOnly && link.hits > 1) return;
        if (link.delay) action.mDelayUs = link.delayUs;
        else action.mDrop = true;
    }
};

struct PingResult { unsigned callbacks, received, completed, seq, rtt; };

static otPingSenderConfig PingConfig(Node &to, PingResult &result)
{
    otPingSenderConfig config{};
    config.mDestination = to.Get<Mle::Mle>().GetMeshLocalEid();
    config.mSize = 32;
    config.mHopLimit = 64;
    config.mCount = 1;
    config.mTimeout = 1000;
    config.mCallbackContext = &result;
    config.mReplyCallback = [](const otPingSenderReply *reply, void *context) {
        VerifyOrQuit(reply->mSize == 32);
        static_cast<PingResult *>(context)->seq = reply->mSequenceNumber;
        static_cast<PingResult *>(context)->rtt = reply->mRoundTripTime;
        ++static_cast<PingResult *>(context)->callbacks;
    };
    config.mStatisticsCallback = [](const otPingSenderStatistics *stats, void *context) {
        auto &out = *static_cast<PingResult *>(context);
        VerifyOrQuit(!out.completed && stats->mSentCount == 1);
        out.received = stats->mReceivedCount;
        ++out.completed;
    };
    return config;
}

static void Probe(Core &sim, Node &from, Node &to, const lab_echo_metrics &source,
                  const lab_echo_metrics &dest, Fault fault, char sender)
{
    const auto requests = dest.requests, replies = source.replies;
    const uint32_t start = otPlatAlarmMilliGetNow();
    const bool outbound = fault == Fault::Request || fault == Fault::LateRequest;
    LinkFault link{outbound ? from.GetId() : to.GetId(), outbound ? to.GetId() : from.GetId(),
                   fault == Fault::LateRequest || fault == Fault::LateReply || fault == Fault::Boundary, 0};
    PingResult result{};
    auto config = PingConfig(to, result);
    if (fault != Fault::None) sim.SetRadioImpairmentHook(LinkFault::Apply, &link);
    SuccessOrQuit(otPingSenderPing(&from.GetInstance(), &config));
    sim.AdvanceTime(950);
    if (fault != Fault::None) VerifyOrQuit(!result.completed && !result.callbacks);
    sim.AdvanceTime(100);
    sim.SetRadioImpairmentHook(nullptr);
    const unsigned success = fault == Fault::None;
    VerifyOrQuit(success || link.hits);
    VerifyOrQuit(result.completed == 1 && result.received == success && result.callbacks == success);
    VerifyOrQuit(dest.requests - requests == unsigned(!outbound) && source.replies - replies == success);
    if (fault == Fault::Boundary) {
        // Sample immediately after timeout, then deliberately start a new
        // command before the queued reply arrives. Suppress its own reply.
        auto &receiver = to.GetInstance();
        const auto mode = otIcmp6GetEchoMode(&receiver);
        otIcmp6SetEchoMode(&receiver, OT_ICMP6_ECHO_HANDLER_DISABLED);
        PingResult next{};
        config.mCallbackContext = &next;
        SuccessOrQuit(otPingSenderPing(&from.GetInstance(), &config));
        sim.AdvanceTime(450);
        VerifyOrQuit(dest.requests - requests == 2 && source.replies - replies == 1);
        // The late reply belongs to the old request even though the
        // second request has already arrived at the destination.
        const uint16_t old = dest.history.req[requests % LAB_ECHO_DEPTH];
        VerifyOrQuit(source.history.reply[replies % LAB_ECHO_DEPTH] == old &&
                     dest.history.req[(requests + 1) % LAB_ECHO_DEPTH] == static_cast<uint16_t>(old + 1));
        VerifyOrQuit(!next.completed && !next.callbacks);
        sim.AdvanceTime(600);
        VerifyOrQuit(next.completed == 1 && !next.received && !next.callbacks);
        otIcmp6SetEchoMode(&receiver, mode);
    } else {
        sim.AdvanceTime(450);
        VerifyOrQuit(dest.requests - requests == unsigned(fault != Fault::Request));
    }
    VerifyOrQuit(source.replies - replies == unsigned(success || link.delay));
    const auto req = requests % LAB_ECHO_DEPTH, rep = replies % LAB_ECHO_DEPTH;
    const auto next = (requests + 1) % LAB_ECHO_DEPTH;
    const auto reqMs = dest.history.req_ms[req], replyMs = source.history.reply_ms[rep];
    const bool gotReq = dest.requests != requests, gotReply = source.replies != replies;
    const bool boundary = fault == Fault::Boundary;
    // Nexus shares a single millisecond clock across nodes. Compute elapsed
    // times unsigned so a wrap between request and reply remains valid.
    if (gotReq)
    {
        const uint32_t elapsed = reqMs - start;
        VerifyOrQuit(fault == Fault::LateRequest ? elapsed >= 1200 && elapsed <= 1500 : elapsed < 1000);
    }
    if (success || link.delay)
    {
        const uint16_t seq = source.history.reply[replies % LAB_ECHO_DEPTH];
        VerifyOrQuit(seq == dest.history.req[requests % LAB_ECHO_DEPTH]);
        VerifyOrQuit(replyMs - start >= reqMs - start && replyMs - start <= 1500);
        if (success) VerifyOrQuit(result.rtt < 1000 && seq == result.seq && replyMs - start == result.rtt);
        if (fault == Fault::LateReply || boundary) VerifyOrQuit(replyMs - reqMs >= 1200);
    }
    if (boundary)
    {
        const uint32_t elapsed = dest.history.req_ms[next] - start;
        VerifyOrQuit(elapsed >= 1050 && elapsed < replyMs - start);
    }
    VerifyOrQuit(result.completed == 1 && result.received == success && result.callbacks == success);
    static const char *const names[] = {"ok", "request", "reply", "late_request", "late_reply", "boundary"};
    printf("echo case=%s from=%c start_ms=%u req_seq=%d req_ms=%lld reply_seq=%d reply_ms=%lld "
           "next_seq=%d next_ms=%lld\n",
           names[static_cast<unsigned>(fault)], sender, unsigned(start),
           gotReq ? dest.history.req[req] : -1, gotReq ? reqMs : -1LL,
           gotReply ? source.history.reply[rep] : -1, gotReply ? replyMs : -1LL,
           boundary ? dest.history.req[next] : -1, boundary ? dest.history.req_ms[next] : -1LL);
}

#include "echo_reorder.hpp"

// Compare the firmware callback with the ping sender on both sides
// of its timer. Delay the reply only, never the opening request.
enum class Sweep { Immediate, Delayed, Settled, Fixed };

static void Deadline(Core &sim, Node &from, Node &to, const lab_echo_metrics &source,
                     const lab_echo_metrics &dest, char sender, Sweep sweep, uint32_t fixedUs,
                     uint32_t slotUs = 0, uint32_t singleUs = 0)
{
    // This two-node simulation runs one sweep at a time. The neighbor
    // callback has no context argument. Observe only the target's EUI-64.
    static struct {
        otInstance *target;
        uint64_t start;
        int router, removed, added;
        int Elapsed() const { return static_cast<int>(Core::Get().GetNowMicro64() - start); }
    } transition;
    auto roleChanged = [](otChangedFlags flags, void *) {
        if ((flags & OT_CHANGED_THREAD_ROLE) && otThreadGetDeviceRole(transition.target) == OT_DEVICE_ROLE_ROUTER)
            transition.router = transition.Elapsed();
    };
    SuccessOrQuit(otSetStateChangedCallback(&to.GetInstance(), roleChanged, nullptr));
    otThreadRegisterNeighborTableCallback(&from.GetInstance(), [](otNeighborTableEvent event,
                                                                 const otNeighborTableEntryInfo *entry) {
        if (event != OT_NEIGHBOR_TABLE_EVENT_CHILD_REMOVED && event != OT_NEIGHBOR_TABLE_EVENT_ROUTER_ADDED) return;
        const bool removed = event == OT_NEIGHBOR_TABLE_EVENT_CHILD_REMOVED;
        const auto &addr = removed ? entry->mInfo.mChild.mExtAddress : entry->mInfo.mRouter.mExtAddress;
        if (!std::memcmp(&addr, otLinkGetExtendedAddress(transition.target), sizeof(addr)))
            (removed ? transition.removed : transition.added) = transition.Elapsed();
    });
    unsigned early = 0, tied = 0, credited = 0, late = 0, missing = 0, promotions = 0;
    for (uint32_t delay = 988000; delay <= 1002000; delay += 250) {
        transition = {&to.GetInstance(), sim.GetNowMicro64(), -1, -1, -1};
        const auto requests = dest.requests, replies = source.replies;
        PingResult result{};
        auto config = PingConfig(to, result);
        const uint32_t hold = delay == slotUs ? singleUs :
                              sweep == Sweep::Fixed ? fixedUs : sweep == Sweep::Immediate ? 0u : delay;
        LinkFault link{to.GetId(), from.GetId(), true, 0, hold};
        link.transmitter = &to.GetInstance();
        link.firstOnly = delay == slotUs;
        sim.SetRadioImpairmentHook(LinkFault::Apply, &link);
        const auto role = otThreadGetDeviceRole(&to.GetInstance());
        const auto before = otLinkGetCounters(&from.GetInstance())->mRxErrUnknownNeighbor;
        const auto sec = otLinkGetCounters(&from.GetInstance())->mRxErrSec;
        const uint32_t start = otPlatAlarmMilliGetNow();
        SuccessOrQuit(otPingSenderPing(&from.GetInstance(), &config));
        sim.AdvanceTime(1500);
        sim.SetRadioImpairmentHook(nullptr);
        VerifyOrQuit(link.hits && dest.requests - requests == 1);
        VerifyOrQuit(result.completed == 1 && result.received == result.callbacks && result.callbacks <= 1);
        const bool promoted = role == OT_DEVICE_ROLE_CHILD &&
                              otThreadGetDeviceRole(&to.GetInstance()) == OT_DEVICE_ROLE_ROUTER;
        const auto unknown = otLinkGetCounters(&from.GetInstance())->mRxErrUnknownNeighbor - before;
        if (delay == slotUs) {
            VerifyOrQuit(source.replies - replies <= 1);
            printf("single start_us=%llu request_ms=%u reply_seq=%d credited=%u sec=%u\n",
                   static_cast<unsigned long long>(transition.start), dest.history.req_ms[requests % LAB_ECHO_DEPTH],
                   source.replies == replies ? -1 : int(source.history.reply[replies % LAB_ECHO_DEPTH]),
                   result.received, otLinkGetCounters(&from.GetInstance())->mRxErrSec - sec);
        }
        if (promoted) {
            ++promotions;
            // A multi-hit interval can include control traffic. This is the
            // first scheduled frame delivery, not a decoded echo timestamp.
            VerifyOrQuit(link.firstRole == OT_DEVICE_ROLE_CHILD || link.firstRole == OT_DEVICE_ROLE_ROUTER);
            printf("first_frame role=%s\n", link.firstRole == OT_DEVICE_ROLE_CHILD ? "child" : "router");
            printf("promotion from=%c seq=%u delay_us=%u hits=%u first_due_us=%llu router_us=%d "
                   "removed_us=%d added_us=%d unknown=%u missing=%u\n",
                   sender, unsigned(dest.history.req[requests % LAB_ECHO_DEPTH]), link.delayUs, link.hits,
                   static_cast<unsigned long long>(link.firstDue - transition.start), transition.router,
                   transition.removed, transition.added, unknown, unsigned(source.replies == replies));
        }
        if (source.replies == replies) {
            VerifyOrQuit(!result.received);
            VerifyOrQuit((sweep == Sweep::Delayed || sweep == Sweep::Fixed) &&
                         promoted && unknown == 1 && link.hits == 1);
            printf("missing delay_us=%u child_to_router=1 unknown=%u\n", hold, unknown);
            ++missing;
            continue;
        }
        VerifyOrQuit(source.replies - replies == 1);
        const auto rep = replies % LAB_ECHO_DEPTH;
        const auto seq = source.history.reply[rep];
        const uint32_t elapsed = source.history.reply_ms[rep] - start;
        VerifyOrQuit(dest.history.req[requests % LAB_ECHO_DEPTH] == seq);
        if (result.received) VerifyOrQuit(result.seq == seq && result.rtt == elapsed);
        if (elapsed < config.mTimeout) {
            VerifyOrQuit(result.received);
            ++early;
        } else if (elapsed == config.mTimeout) {
            ++tied;
            credited += result.received;
        } else {
            VerifyOrQuit(!result.received);
            ++late;
        }
    }
    otThreadRegisterNeighborTableCallback(&from.GetInstance(), nullptr);
    otRemoveStateChangeCallback(&to.GetInstance(), roleChanged, nullptr);
    if (sweep == Sweep::Fixed) VerifyOrQuit(early + missing == 57);
    else VerifyOrQuit(sweep == Sweep::Immediate ? early == 57 : early && late);
    printf("deadline from=%c early=%u tied=%u credited_at_tie=%u late=%u missing=%u promotions=%u\n",
           sender, early, tied, credited, late, missing, promotions);
}

#include "echo_edge.hpp"

static struct {
    otInstance *instance;
    unsigned count;
    uint16_t seq;
    char outcome;
} handling{};

extern "C" void lab_echo_outcome(otInstance *instance, uint16_t seq, char outcome)
{
    handling = {instance, handling.count + 1, seq, outcome};
}

extern "C" int host_echo_lwip(const uint8_t *request, uint8_t *reply, bool reject);
#include "echo_pressure.hpp"

// Mirror esp_openthread_netif_glue_init's filtering and echo mode. The
// callback hands the packet to either a stub or lwIP.
enum class HostMode { Stub, Lwip, Missed, Full, Pending, Coalesced, AlarmNormal, AlarmHeld };
static void HostEcho(Core &sim, Node &a, Node &b, const lab_echo_metrics &left, const lab_echo_metrics &right,
                     HostMode scenario)
{
    const bool held = scenario == HostMode::AlarmHeld;
    const bool alarm = held || scenario == HostMode::AlarmNormal;
    const bool lwip = scenario != HostMode::Stub;
    const bool pressure = scenario == HostMode::Full || scenario == HostMode::Pending || scenario == HostMode::Coalesced;
    const bool queue = pressure || scenario == HostMode::Missed;
    struct Host {
        uint8_t request[80]; // IPv6, ICMPv6 echo header, 32 bytes of ping data
        unsigned count;
    } host{};
    auto *ot = &b.GetInstance();
    otIp6SetReceiveCallback(ot, [](otMessage *msg, void *context) {
        auto &h = *static_cast<Host *>(context);
        uint8_t packet[80];
        if (otMessageGetLength(msg) == sizeof(packet) &&
            otMessageRead(msg, 0, packet, sizeof(packet)) == sizeof(packet) &&
            packet[6] == 58 && packet[40] == 128) {
            VerifyOrQuit(otMessageGetOrigin(msg) == OT_MESSAGE_ORIGIN_THREAD_NETIF && !packet[41]);
            memcpy(h.request, packet, sizeof(packet));
            ++h.count;
        }
        otMessageFree(msg);
    }, &host);
    otIp6SetReceiveFilterEnabled(ot, true);
    otIcmp6SetEchoMode(ot, OT_ICMP6_ECHO_HANDLER_RLOC_ALOC_ONLY);
    enum Mode { Silent, Stub, Accepted, Rejected, Delayed, MissWake, DrainBoth, Locator };
    if (queue && !pressure) echo_queue_start(ot);
    uint32_t missedStart = 0;
    uint16_t missedSeq = 0;
    uint16_t previous = 0;
    bool havePrevious = false;
    auto probe = [&](Mode mode) {
        const uint32_t start = otPlatAlarmMilliGetNow();
        unsigned depth = 0, wakes = 0;
        if (queue) VerifyOrQuit(echo_queue_depth() == unsigned(mode == DrainBoth) && !echo_queue_wakes());
        const auto requests = right.requests, replies = left.replies;
        const auto before = host.count;
        const auto handled = handling.count;
        PingResult result{};
        auto config = PingConfig(b, result);
        config.mSource = a.Get<Mle::Mle>().GetMeshLocalEid();
        if (mode == Locator) config.mDestination = b.Get<Mle::Mle>().GetMeshLocalRloc();
        SuccessOrQuit(otPingSenderPing(&a.GetInstance(), &config));
        sim.AdvanceTime(250);
        VerifyOrQuit(right.requests == requests + 1);
        const auto seq = right.history.req[requests % LAB_ECHO_DEPTH];
        if (havePrevious) VerifyOrQuit(seq == static_cast<uint16_t>(previous + 1));
        previous = seq;
        havePrevious = true;
        if (mode != Locator) {
            auto *p = host.request;
            VerifyOrQuit(host.count == before + 1 && !result.callbacks && left.replies == replies &&
                         !memcmp(p + 8, config.mSource.mFields.m8, 16) &&
                         !memcmp(p + 24, config.mDestination.mFields.m8, 16) && (p[46] << 8 | p[47]) == seq);
            uint8_t output[sizeof(host.request)]{};
            if (lwip) {
                // Retain the rejected packet for validation too. Only an
                // accepted host output may enter the Thread transmit path.
                int length = host_echo_lwip(p, output, mode == Rejected);
                VerifyOrQuit(length == (mode == Rejected ? 0 : int(sizeof(output))));
                VerifyOrQuit((output[0] >> 4) == 6 && !output[4] && output[5] == 40 &&
                             output[6] == 58 && output[7] && output[40] == 129 && !output[41] &&
                             !memcmp(output + 8, p + 24, 16) && !memcmp(output + 24, p + 8, 16) &&
                             !memcmp(output + 44, p + 44, sizeof(output) - 44));
                unsigned sum = 40 + 58;
                for (unsigned i = 8; i < sizeof(output); i += 2) sum += (output[i] << 8) | output[i+1];
                VerifyOrQuit(sum % 65535 == 0);
            } else if (mode == Stub) {
                // Preserve the request ID, sequence and timestamp. Swapping
                // addresses leaves the IPv6 pseudo-header sum unchanged.
                memcpy(p + 8, config.mDestination.mFields.m8, 16);
                memcpy(p + 24, config.mSource.mFields.m8, 16);
                p[40] = 129;
                p[42] = p[43] = 0;
                unsigned sum = 40 + 58;
                for (unsigned i = 8; i < sizeof(host.request); i += 2) sum += (p[i] << 8) | p[i+1];
                while (sum >> 16) sum = (sum & 0xffff) + (sum >> 16);
                p[42] = uint8_t(~sum >> 8);
                p[43] = uint8_t(~sum);
            }
            if (queue) {
                const bool miss = mode == MissWake;
                const int pushed = echo_queue_push(output, miss);
                depth = echo_queue_depth();
                wakes = echo_queue_wakes();
                VerifyOrQuit(pushed == (miss ? 2 : 0) && depth == (mode == DrainBoth ? 2u : 1u) &&
                             wakes == unsigned(!miss));
                if (miss) {
                    missedStart = start;
                    missedSeq = seq;
                } else {
                    echo_queue_drain();
                    VerifyOrQuit(!echo_queue_depth() && !echo_queue_wakes());
                }
            } else if (mode == Accepted || mode == Delayed) {
                // Same attached-device settings as ESP's netif glue. Submit
                // directly here instead of modeling its eventfd and queue.
                otMessageSettings settings{};
                settings.mLinkSecurityEnabled = true;
                settings.mPriority = OT_MESSAGE_PRIORITY_NORMAL;
                auto *reply = otIp6NewMessage(ot, &settings);
                VerifyOrQuit(reply);
                SuccessOrQuit(otMessageAppend(reply, output, sizeof(output)));
                if (mode == Delayed && alarm) {
                    // Defer only the sender's platform millisecond alarm.
                    // Submit the same lwIP output at +1005 ms in both runs.
                    sim.AdvanceTime(749);
                    VerifyOrQuit(!result.completed && !result.callbacks && left.replies == replies);
                    if (held) otPlatAlarmMilliStartAt(&a.GetInstance(), start, 1100);
                    sim.AdvanceTime(6);
                    VerifyOrQuit(result.completed == unsigned(!held) && !result.callbacks &&
                                 otPlatAlarmMilliGetNow() - start == 1005);
                } else if (mode == Delayed) {
                    // Hold an accepted message past the one-second CLI wait.
                    sim.AdvanceTime(950);
                    VerifyOrQuit(result.completed == 1 && !result.received && !result.callbacks &&
                                 left.replies == replies && otPlatAlarmMilliGetNow() - start == 1200);
                }
                SuccessOrQuit(otIp6Send(ot, reply));
            } else if (mode == Stub) {
                auto *reply = otIp6NewMessageFromBuffer(ot, p, sizeof(host.request), nullptr);
                VerifyOrQuit(reply);
                otMessageSetOrigin(reply, OT_MESSAGE_ORIGIN_HOST_UNTRUSTED);
                SuccessOrQuit(otIp6Send(ot, reply));
            }
        }
        sim.AdvanceTime(mode == Delayed ? (alarm ? 295 : 100) : 1050);
        const unsigned observed = mode != Silent && mode != Rejected && mode != MissWake;
        const unsigned success = observed && (mode != Delayed || held);
        VerifyOrQuit(handling.count == handled + 1 && handling.instance == ot && handling.seq == seq &&
                     handling.outcome == (mode == Locator ? 'q' : 's'));
        VerifyOrQuit(result.completed == 1 && result.received == success && result.callbacks == success &&
                     host.count - before == unsigned(mode != Locator) && right.requests == requests + 1 &&
                     left.replies - replies == observed + unsigned(mode == DrainBoth));
        if (success) VerifyOrQuit(result.seq == seq);
        auto slot = replies % LAB_ECHO_DEPTH;
        uint32_t late = 0;
        if (mode == DrainBoth) {
            // Queue order need not determine radio arrival order. Require
            // exactly one callback for each sequence and only one CLI reply.
            const auto other = (replies + 1) % LAB_ECHO_DEPTH;
            const auto old = left.history.reply[slot] == missedSeq ? slot : other;
            slot = old == slot ? other : slot;
            VerifyOrQuit(start - missedStart == 30000 && left.history.reply[old] == missedSeq);
            late = left.history.reply_ms[old] - missedStart;
            VerifyOrQuit(late >= 30250 && late <= 31300);
        }
        if (observed) VerifyOrQuit(left.history.reply[slot] == seq);
        const uint32_t elapsed = observed ? left.history.reply_ms[slot] - start : 0;
        if (mode == Delayed && alarm) {
            VerifyOrQuit(elapsed >= 1005 && elapsed < 1100 && (!held || result.rtt == elapsed));
            printf("alarm held=%u seq=%u request=%u reply=%u received=%u\n", unsigned(held), unsigned(seq),
                   unsigned(right.history.req_ms[requests % LAB_ECHO_DEPTH] - start), unsigned(elapsed), result.received);
        } else if (mode == Delayed) VerifyOrQuit(elapsed >= 1200 && elapsed <= 1300);
        if (queue) {
            VerifyOrQuit(echo_queue_depth() == unsigned(mode == MissWake) && !echo_queue_wakes());
            if (success) VerifyOrQuit(result.rtt == elapsed && elapsed < 1000);
            printf("queue_echo target=%s seq=%u outcome=%c callback=%u push=%s depth=%u wakes=%u delivered=%u received=%u start_ms=%u\n",
                   mode == Locator ? "rloc" : "mleid", unsigned(seq), handling.outcome, host.count - before,
                   mode == Locator ? "bypass" : mode == MissWake ? "failed" : "ok",
                   depth, wakes, unsigned(left.replies - replies), result.received, unsigned(start));
            if (mode == DrainBoth) printf("queue_late seq=%u elapsed_ms=%u\n", unsigned(missedSeq), unsigned(late));
            sim.AdvanceTime(28700);
            VerifyOrQuit(left.replies - replies == observed + unsigned(mode == DrainBoth) &&
                         right.requests == requests + 1 && result.callbacks == success && result.completed == 1);
        } else if (lwip) {
            const uint32_t requestMs = right.history.req_ms[requests % LAB_ECHO_DEPTH] - start;
            VerifyOrQuit(requestMs <= 250);
            printf("lwip_echo target=%s seq=%u outcome=%c callback=%u output=%s received=%u reply_ms=%d start_ms=%u request_ms=%u\n",
                   mode == Locator ? "rloc" : "mleid", unsigned(seq), handling.outcome, host.count - before,
                   mode == Locator ? "bypass" : mode == Rejected ? "rejected" : "accepted",
                   result.received, observed ? int(elapsed) : -1, unsigned(start), unsigned(requestMs));
            // Match the endurance collector's 30-second command spacing.
            sim.AdvanceTime(28700);
        } else {
            printf("host_echo target=%s callback=%u stub=%u received=%u outcome=%c\n", mode == Locator ? "rloc" : "mleid",
                   host.count - before, unsigned(mode == Stub), result.received, handling.outcome);
        }
    };
    if (pressure) {
        QueuePressure(sim, a, b, left, right, host.request, host.count,
                      scenario == HostMode::Coalesced ? 10 : scenario == HostMode::Pending ? 1 : 0);
        previous = handling.seq;
        havePrevious = true;
        probe(Accepted);
    } else if (queue) {
        probe(Accepted);
        probe(MissWake);
        probe(DrainBoth);
        probe(Accepted);
    } else if (lwip) {
        probe(Accepted);
        probe(Rejected);
        probe(Accepted);
        probe(Delayed);
        probe(Accepted);
    } else {
        probe(Silent);
        probe(Stub);
    }
    probe(Locator);
    otIp6SetReceiveCallback(ot, nullptr, nullptr);
    if (queue) lab_echo_queue_print();
    puts(pressure ? "PASS  queue saturation and fresh ping after drain" :
         queue ? "PASS  retained lwIP response and fresh ping after missed queue notification" :
         lwip ? "PASS  locator-only OpenThread echo and lwIP output recovery" :
                "PASS  locator-only OpenThread echo and simulated host response");
}

int main(int argc, char **argv)
{
    if (argc == 3 && !strcmp(argv[1], "--edge")) return EdgeTrial(argv[2], true);
    if (argc == 3 && !strcmp(argv[1], "--keep-edge-down")) return EdgeTrial(argv[2], false);
    bool loss = argc == 2 && !strcmp(argv[1], "--loss");
    HostMode scenario = HostMode::Stub;
    if (argc == 2 && !strcmp(argv[1], "--queue-echo")) scenario = HostMode::Missed;
    if (argc == 2 && !strcmp(argv[1], "--lwip-echo")) scenario = HostMode::Lwip;
    if (argc == 2 && !strcmp(argv[1], "--full-queue")) scenario = HostMode::Full;
    if (argc == 2 && !strcmp(argv[1], "--pending-queue")) scenario = HostMode::Pending;
    if (argc == 2 && !strcmp(argv[1], "--coalesced-queue")) scenario = HostMode::Coalesced;
    if (argc == 2 && !strcmp(argv[1], "--alarm-normal")) scenario = HostMode::AlarmNormal;
    if (argc == 2 && !strcmp(argv[1], "--alarm-held")) scenario = HostMode::AlarmHeld;
    bool hostEcho = scenario != HostMode::Stub || (argc == 2 && !strcmp(argv[1], "--host-echo"));
    bool settled = argc == 2 && !strcmp(argv[1], "--settled");
    bool immediate = argc == 2 && !strcmp(argv[1], "--immediate");
    bool fixed = argc == 3 && !strcmp(argv[1], "--promotion-ms");
    auto number = [](const char *s, size_t digits) {
        VerifyOrQuit(*s && strlen(s) <= digits);
        uint32_t n = 0;
        for (; *s; ++s) {
            VerifyOrQuit(*s >= '0' && *s <= '9');
            n = n * 10 + (*s - '0');
        }
        return n;
    };
    if (argc == 3 && !strcmp(argv[1], "--edge-spacing-ms")) {
        unsigned spacing = number(argv[2], 4);
        VerifyOrQuit(spacing >= 1300 && spacing <= 2500);
        return EdgeTrial("forward", true, spacing);
    }
    uint32_t fixedUs = 0;
    if (fixed) {
        fixedUs = number(argv[2], 3) * 1000;
        VerifyOrQuit(fixedUs <= 900000);
        printf("fixed delay_us=%u\n", fixedUs);
    }
    bool single = argc == 4 && !strcmp(argv[1], "--single-hold");
    uint32_t slotUs = 0, singleUs = 0;
    if (single) {
        // Select the probe by its original delay in the deadline sweep.
        slotUs = number(argv[2], 7);
        singleUs = number(argv[3], 7);
        VerifyOrQuit(slotUs >= 988000 && slotUs <= 1002000 && slotUs % 250 == 0 && singleUs <= 1002000);
    }
    bool deadline = single || fixed || immediate || settled || (argc == 2 && !strcmp(argv[1], "--deadline"));
    VerifyOrQuit(argc == 1 || loss || deadline || hostEcho);
    lab_echo_metrics left{}, right{};
    Core sim;
    Node &a = sim.CreateNode(), &b = sim.CreateNode();
    sim.AdvanceTime(0);
    SuccessOrQuit(lab_echo_register(&a.GetInstance(), &left));
    SuccessOrQuit(lab_echo_register(&b.GetInstance(), &right));
#if OPENTHREAD_CONFIG_RADIO_LINK_TREL_ENABLE
    if (loss || deadline || scenario == HostMode::AlarmNormal || scenario == HostMode::AlarmHeld) {
        otTrelSetEnabled(&a.GetInstance(), false);
        otTrelSetEnabled(&b.GetInstance(), false);
    }
#endif
    a.Form();
    sim.AdvanceTime(15000);
    b.Join(a, Node::kAsFtd);
    sim.AdvanceTime(30000);
    VerifyOrQuit(b.Get<Mle::Mle>().IsAttached());
    if (hostEcho) {
        sim.AdvanceTime(120000);
        VerifyOrQuit(b.Get<Mle::Mle>().IsRouter());
        HostEcho(sim, a, b, left, right, scenario);
        return 0;
    }
    if (deadline) {
        Probe(sim, a, b, left, right, Fault::None, 'A');
        Probe(sim, b, a, right, left, Fault::None, 'B');
        for (bool request : {false, true}) {
            const bool forward = Reorder(sim, a, b, left, right, request);
            const bool reverse = Reorder(sim, b, a, right, left, request);
            VerifyOrQuit(forward || reverse);
        }
        if (settled) {
            sim.AdvanceTime(120000);
            VerifyOrQuit(otThreadGetDeviceRole(&b.GetInstance()) == OT_DEVICE_ROLE_ROUTER);
        }
        const auto sweep = fixed ? Sweep::Fixed : immediate ? Sweep::Immediate : settled ? Sweep::Settled : Sweep::Delayed;
        Deadline(sim, a, b, left, right, 'A', sweep, fixedUs, slotUs, singleUs);
        Deadline(sim, b, a, right, left, 'B', sweep, fixedUs);
        puts("PASS  echo deadline sweep in both directions");
        return 0;
    }
    if (loss) {
        // One five-minute health interval per fault and direction. Keep
        // the reverse probe healthy and check recovery in the same interval.
        for (Fault fault : {Fault::Request, Fault::Reply, Fault::LateRequest, Fault::LateReply}) {
            for (bool reverse : {false, true}) {
                const auto aReq = left.requests, aRep = left.replies;
                const auto bReq = right.requests, bRep = right.replies;
                for (unsigned i = 0; i < 10; ++i) {
                    Probe(sim, a, b, left, right, !reverse && i == 1 ? fault : Fault::None, 'A');
                    Probe(sim, b, a, right, left, reverse && i == 2 ? fault : Fault::None, 'B');
                    sim.AdvanceTime(27000);
                }
                unsigned requests = fault == Fault::Request ? 9 : 10;
                unsigned replies = (fault == Fault::LateRequest || fault == Fault::LateReply) ? 10 : 9;
                VerifyOrQuit(left.requests - aReq == (reverse ? requests : 10) &&
                             right.replies - bRep == (reverse ? replies : 10) &&
                             right.requests - bReq == (reverse ? 10 : requests) &&
                             left.replies - aRep == (reverse ? 10 : replies));
            }
        }
        Probe(sim, a, b, left, right, Fault::Boundary, 'A');
        Probe(sim, a, b, left, right, Fault::None, 'A');
        Probe(sim, b, a, right, left, Fault::Boundary, 'B');
        Probe(sim, b, a, right, left, Fault::None, 'B');
        puts("PASS  both mesh directions distinguish dropped requests, dropped replies and late replies");
        return 0;
    }
    for (unsigned i = 0; i < 10; i++) {
        a.SendEchoRequest(b.Get<Mle::Mle>().GetMeshLocalEid(), 100 + i, 32, 64);
        sim.AdvanceTime(1000);
        b.SendEchoRequest(a.Get<Mle::Mle>().GetMeshLocalEid(), 200 + i, 32, 64);
        sim.AdvanceTime(1000);
    }
    for (unsigned size : {8, 31, 33, 1232}) {
        a.SendEchoRequest(b.Get<Mle::Mle>().GetMeshLocalEid(), 300 + size, size, 64);
        sim.AdvanceTime(2000);
    }
    VerifyOrQuit(left.requests == 10 && left.replies == 10 && right.requests == 10 && right.replies == 10);
    otIcmp6SetEchoMode(&b.GetInstance(), OT_ICMP6_ECHO_HANDLER_DISABLED);
    a.SendEchoRequest(b.Get<Mle::Mle>().GetMeshLocalEid(), 400, 32, 64);
    sim.AdvanceTime(2000);
    VerifyOrQuit(right.requests == 11 && left.replies == 10);
    puts("PASS  local 32-byte echo counters separate receipt from a missing reply");
    return 0;
}
