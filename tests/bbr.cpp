#include <mutex>
#include <openthread/platform/alarm-milli.h>
#include "test_platform.h"
#include "test_util.h"
#include "backbone_router/multicast_listeners_table.hpp"
#include "instance/instance.hpp"
extern "C" {
#include "bbr_observer.h"
#include "mld.h"
#include "mcast_fixture.h"
}

static uint32_t now;
extern "C" uint32_t otPlatAlarmMilliGetNow(void) { return now; }

int main()
{
    auto *instance = testInitInstance();
    VerifyOrQuit(instance);
    auto &table = instance->Get<ot::BackboneRouter::MulticastListenersTable>();
    ot::Ip6::Address group, other, global;
    SuccessOrQuit(group.FromString("ff35:40:fd12:3456:789a:bcde::1234"));
    SuccessOrQuit(other.FromString("ff05::1235"));
    SuccessOrQuit(global.FromString("ff0e::1236"));
    mcast_tracker tracker;
    mcast_config config = mcast_config_default();
    config.max_per_link = 1;
    VerifyOrQuit(mcast_tracker_init(&tracker, &config) == MCAST_OK);
    bbr_observer observer = {};
    auto poll = [&]() {
        return bbr_observer_poll(&observer, instance, &tracker, OT_BACKBONE_ROUTER_STATE_PRIMARY, now);
    };
    auto present = [&](const ot::Ip6::Address &addr) {
        return mcast_has_listener(&tracker, MCAST_LINK_THREAD, addr.mFields.m8, now);
    };
    VerifyOrQuit(mcast_join(&tracker, MCAST_LINK_ETHERNET, group.mFields.m8, 0, 60000, now) == MCAST_OK);
    SuccessOrQuit(table.Add(group, ot::TimeMilli(2000)));
    SuccessOrQuit(table.Add(global, ot::TimeMilli(30000)));
    VerifyOrQuit(poll() && present(group) && !present(global));
    now = 500;
    SuccessOrQuit(table.Add(group, ot::TimeMilli(5000)));
    VerifyOrQuit(!observer.dirty);
    now = 1000;
    VerifyOrQuit(poll());
    now = 2000;
    VerifyOrQuit(present(group));
    now = 4999;
    VerifyOrQuit(present(group));
    now = 5000;
    VerifyOrQuit(!present(group));
    // Other SDK timers can precede the listener timer in the alarm queue.
    for (unsigned i = 0; i < 32 && table.Has(group); ++i) otPlatAlarmMilliFired(instance);
    VerifyOrQuit(!table.Has(group) && observer.dirty && poll() && !present(group));

    // A zero-second remainder must not be interpreted as a new hour.
    SuccessOrQuit(table.Add(other, ot::TimeMilli(5999)));
    VerifyOrQuit(observer.dirty && poll() && !present(other));
    table.Remove(other);
    SuccessOrQuit(table.Add(group, ot::TimeMilli(20000)));
    VerifyOrQuit(poll() && present(group));
    SuccessOrQuit(table.Add(other, ot::TimeMilli(25000)));
    VerifyOrQuit(!poll() && !present(group) && !present(other));
    table.Remove(group);
    VerifyOrQuit(observer.dirty && poll() && present(other));
    table.Remove(other);
    VerifyOrQuit(observer.dirty && poll() && !present(other));
    SuccessOrQuit(table.Add(group, ot::TimeMilli(20000)));
    VerifyOrQuit(poll() && present(group));
    VerifyOrQuit(!bbr_observer_poll(&observer, instance, &tracker, OT_BACKBONE_ROUTER_STATE_SECONDARY, now));
    VerifyOrQuit(!present(group) && poll() && present(group));
    // A rollback inside the polling interval must also fence the source.
    now += 100;
    VerifyOrQuit(poll());
    now--;
    VerifyOrQuit(!poll() && !observer.instance);
    now++;
    VerifyOrQuit(!present(group) && poll() && present(group));
    bbr_observer_stop(&observer, now);
    table.Clear();
    VerifyOrQuit(!observer.dirty && !present(group) && !mcast_is_enabled(&tracker));
    VerifyOrQuit(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, group.mFields.m8, now));

    // Rebind to a fresh tracker clock without rewinding OpenThread's timer.
    mcast_tracker fresh;
    VerifyOrQuit(mcast_tracker_init(&fresh, &config) == MCAST_OK);
    VerifyOrQuit(mcast_join(&fresh, MCAST_LINK_THREAD, group.mFields.m8, 0, 60000, 0) == MCAST_OK);
    VerifyOrQuit(mcast_join(&fresh, MCAST_LINK_ETHERNET, group.mFields.m8, 0, 60000, 0) == MCAST_OK);
    VerifyOrQuit(!bbr_observer_poll(&observer, instance, &fresh, OT_BACKBONE_ROUTER_STATE_SECONDARY, 0));
    VerifyOrQuit(!mcast_has_listener(&fresh, MCAST_LINK_THREAD, group.mFields.m8, 0));
    SuccessOrQuit(table.Add(group, ot::TimeMilli(now + 20000)));
    SuccessOrQuit(table.Add(other, ot::TimeMilli(now + 20000)));
    VerifyOrQuit(!bbr_observer_poll(&observer, instance, &fresh, OT_BACKBONE_ROUTER_STATE_PRIMARY, 0));
    VerifyOrQuit(observer.dirty);
    table.Remove(group);
    VerifyOrQuit(bbr_observer_poll(&observer, instance, &fresh, OT_BACKBONE_ROUTER_STATE_PRIMARY, 100));
    VerifyOrQuit(mcast_has_listener(&fresh, MCAST_LINK_THREAD, other.mFields.m8, 100));
    SuccessOrQuit(table.Add(group, ot::TimeMilli(now + 20000)));
    VerifyOrQuit(!bbr_observer_poll(&observer, instance, &fresh, OT_BACKBONE_ROUTER_STATE_PRIMARY, 200));
    bbr_observer_stop(&observer, 200);
    VerifyOrQuit(!observer.dirty && !observer.sampled_ms);
    VerifyOrQuit(mcast_has_listener(&fresh, MCAST_LINK_ETHERNET, group.mFields.m8, 200));
    table.Clear();

    // Exercise the separate producer without a registered callback. The receiver
    // sees only bytes, even when the table changes before delivery.
    bbr_producer producer = {};
    listener_snapshot_rx rx;
    VerifyOrQuit(listener_snapshot_rx_init(&rx, nullptr) == LISTENER_SNAPSHOT_OK);
    uint8_t frame[LISTENER_SNAPSHOT_MAX_LEN];
    size_t len;
    const auto primary = OT_BACKBONE_ROUTER_STATE_PRIMARY;
    // The OT producer and Ethernet consumer share only the mailbox.
    // Serialize copies, never table iteration or tracker updates.
    listener_snapshot_mailbox mailbox;
    listener_snapshot_mailbox_init(&mailbox);
    std::mutex mailbox_lock;
    uint8_t delivery[LISTENER_SNAPSHOT_MAX_LEN];
    auto post = [&](const uint8_t *data, size_t size) {
        std::lock_guard<std::mutex> guard(mailbox_lock);
        return listener_snapshot_post(&mailbox, data, size);
    };
    auto capture = [&](bool attached, otBackboneRouterState role) {
        VerifyOrQuit(bbr_capture(&producer, instance, attached, role, now, frame, sizeof(frame), &len)
                     == LISTENER_SNAPSHOT_OK);
        VerifyOrQuit(post(frame, len) == LISTENER_SNAPSHOT_OK);
    };
    auto service = [&](listener_snapshot_status *status) {
        size_t copied;
        {
            std::lock_guard<std::mutex> guard(mailbox_lock);
            copied = listener_snapshot_take(&mailbox, delivery, sizeof(delivery));
        }
        return listener_snapshot_service(&rx, &tracker, delivery, copied, now, status);
    };
    auto receive = [&]() {
        listener_snapshot_status status = LISTENER_SNAPSHOT_ERR_INVALID_ARG;
        bool live = service(&status);
        VerifyOrQuit(status != LISTENER_SNAPSHOT_ERR_INVALID_ARG);
        VerifyOrQuit(live == (status == LISTENER_SNAPSHOT_OK));
        return status;
    };
    SuccessOrQuit(table.Add(group, ot::TimeMilli(now + 2000)));
    SuccessOrQuit(table.Add(other, ot::TimeMilli(now + 999)));
    VerifyOrQuit(bbr_capture(&producer, instance, true, primary, now, frame, 1, &len)
                 == LISTENER_SNAPSHOT_ERR_NO_SPACE && !len && !producer.seq);
    capture(true, primary);
    VerifyOrQuit(len == listener_snapshot_size(1));
    SuccessOrQuit(table.Add(group, ot::TimeMilli(now + 8000)));
    now += 250;
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_OK && present(group) && !present(other));
    now += 1750;
    VerifyOrQuit(!present(group));
    table.Remove(other);
    capture(true, primary);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_OK && present(group));
    capture(false, primary);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_ROLE_LOST && !present(group));
    capture(true, primary);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_OK && present(group));
    capture(true, OT_BACKBONE_ROUTER_STATE_SECONDARY);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_ROLE_LOST && !present(group));
    capture(true, primary);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_OK && present(group));
    VerifyOrQuit(bbr_capture(&producer, nullptr, true, primary, now, frame, sizeof(frame), &len)
                 == LISTENER_SNAPSHOT_OK);
    VerifyOrQuit(post(frame, len) == LISTENER_SNAPSHOT_OK);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_ERR_OVERFLOW && !present(group));
    VerifyOrQuit(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, group.mFields.m8, now));
    VerifyOrQuit(!mcast_is_enabled(&tracker));
    // Both subscription paths share one consumer. A simulated MLDv2
    // MODE_IS_EXCLUDE report with an empty source list joins the group.
    table.Clear();
    config.has_omr_prefix = true;
    config.omr_prefix[0] = 0xfd;
    config.omr_prefix[1] = 2;
    VerifyOrQuit(mcast_tracker_init(&tracker, &config) == MCAST_OK);
    VerifyOrQuit(listener_snapshot_rx_init(&rx, nullptr) == LISTENER_SNAPSHOT_OK);
    mld_snooper snooper;
    auto policy = mld_config_default();
    policy.passive = true;
    policy.membership_ttl_ms = 3000;
    VerifyOrQuit(mld_init(&snooper, &policy) == MLD_OK);
    uint8_t report[76] = {0x60, 0, 0, 0, 0, 36, 0, 1, 0xfe, 0x80};
    report[23] = 1;
    report[24] = 0xff;
    report[25] = 2;
    report[39] = 0x16;
    const uint8_t alert[] = {58, 0, 5, 2, 0, 0, 1, 0};
    memcpy(report + 40, alert, sizeof(alert));
    report[48] = 143;
    report[55] = 1;
    report[56] = 2;
    memcpy(report + 60, group.mFields.m8, 16);
    uint16_t sum = compute_ip6_checksum(report + 8, report + 24, 58, report + 48, 28);
    report[50] = static_cast<uint8_t>(sum >> 8);
    report[51] = static_cast<uint8_t>(sum);
    auto join = [&]() {
        VerifyOrQuit(mld_process_packet(&snooper, &tracker, MCAST_LINK_ETHERNET,
                                       report, sizeof(report), now, nullptr) == MLD_OK);
    };
    auto probe = [&](mcast_link from, uint8_t id, mcast_reason expected, uint8_t hops = 4, bool local = false) {
        uint8_t packet[54] = {0x60, 0, 0, 0, 0, 9, 17, 4, 0xfd};
        packet[7] = hops;
        packet[9] = from == MCAST_LINK_THREAD ? 2 : 1;
        packet[23] = 1;
        memcpy(packet + 24, group.mFields.m8, 16);
        if (local) {
            memset(packet + 24, 0, 16);
            packet[24] = 0xff;
            packet[25] = 2;
            packet[39] = 1;
        }
        packet[40] = 0xc0;
        packet[42] = 0x15;
        packet[43] = 0xa4;
        packet[45] = 9;
        packet[48] = id;
        set_udp_checksum(packet, 9);
        size_t length = sizeof(packet);
        uint8_t original[sizeof(packet)];
        memcpy(original, packet, length);
        // Consume pending demotions before consulting the old view.
        service(nullptr);
        auto result = listener_snapshot_prepare(&rx, &tracker, from, packet, &length, now);
        VerifyOrQuit(result.reason == expected);
        if (expected == MCAST_ALLOW) {
            VerifyOrQuit(result.egress == (from == MCAST_LINK_THREAD ? MCAST_LINK_ETHERNET : MCAST_LINK_THREAD));
            VerifyOrQuit(length == 49);
            original[7]--;
        } else {
            VerifyOrQuit(result.egress == MCAST_LINK_NONE && length == sizeof(packet));
        }
        VerifyOrQuit(!memcmp(original, packet, sizeof(packet)));
    };
    SuccessOrQuit(table.Add(group, ot::TimeMilli(now + 30000)));
    capture(true, primary);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_OK);
    probe(MCAST_LINK_ETHERNET, 1, MCAST_DENY_DISABLED);
    mcast_set_enabled(&tracker, true);
    probe(MCAST_LINK_ETHERNET, 1, MCAST_DENY_HOP_LIMIT, 1);
    probe(MCAST_LINK_ETHERNET, 1, MCAST_DENY_BAD_SCOPE, 4, true);
    probe(MCAST_LINK_ETHERNET, 1, MCAST_ALLOW);
    probe(MCAST_LINK_ETHERNET, 1, MCAST_DENY_DUPLICATE);
    probe(MCAST_LINK_THREAD, 2, MCAST_DENY_NO_LISTENER);
    join();
    probe(MCAST_LINK_THREAD, 2, MCAST_DENY_BAD_SCOPE, 4, true);
    probe(MCAST_LINK_THREAD, 2, MCAST_ALLOW);
    capture(false, primary);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_ROLE_LOST);
    probe(MCAST_LINK_THREAD, 3, MCAST_DENY_DISABLED);
    probe(MCAST_LINK_ETHERNET, 4, MCAST_DENY_DISABLED);
    table.Remove(group);
    capture(true, primary);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_OK);
    probe(MCAST_LINK_THREAD, 3, MCAST_ALLOW);
    probe(MCAST_LINK_ETHERNET, 4, MCAST_DENY_NO_LISTENER);
    now += 3000;
    probe(MCAST_LINK_THREAD, 5, MCAST_DENY_NO_LISTENER);
    join();
    now += 2001;
    probe(MCAST_LINK_THREAD, 5, MCAST_DENY_DISABLED);
    VerifyOrQuit(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, group.mFields.m8, now));
    capture(true, primary);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_OK);
    probe(MCAST_LINK_THREAD, 5, MCAST_ALLOW);
    // Restart both snapshot endpoints while retaining the Ethernet tracker.
    SuccessOrQuit(table.Add(group, ot::TimeMilli(now + 30000)));
    capture(true, primary);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_OK && present(group));
    producer = {};
    listener_snapshot_mailbox_init(&mailbox);
    VerifyOrQuit(listener_snapshot_rx_init(&rx, nullptr) == LISTENER_SNAPSHOT_OK);
    probe(MCAST_LINK_ETHERNET, 6, MCAST_DENY_DISABLED);
    VerifyOrQuit(!present(group));
    VerifyOrQuit(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, group.mFields.m8, now));
    capture(true, primary);
    VerifyOrQuit(producer.seq == 1 && receive() == LISTENER_SNAPSHOT_OK);
    probe(MCAST_LINK_ETHERNET, 6, MCAST_ALLOW);
    probe(MCAST_LINK_THREAD, 5, MCAST_DENY_DUPLICATE);
    // A demotion overtakes a queued primary table. Late delivery of that
    // table must fail both before and after the marker leaves the slot.
    join();
    capture(true, primary);
    uint8_t late[sizeof(frame)];
    size_t late_len = len;
    memcpy(late, frame, len);
    capture(true, OT_BACKBONE_ROUTER_STATE_SECONDARY);
    VerifyOrQuit(post(late, late_len) == LISTENER_SNAPSHOT_ERR_REPLAY);
    probe(MCAST_LINK_ETHERNET, 7, MCAST_DENY_DISABLED);
    VerifyOrQuit(!present(group) && rx.stats.role_lost == 1);
    VerifyOrQuit(post(late, late_len) == LISTENER_SNAPSHOT_ERR_REPLAY);
    probe(MCAST_LINK_THREAD, 8, MCAST_DENY_DISABLED);
    VerifyOrQuit(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, group.mFields.m8, now));
    auto stats = listener_snapshot_mailbox_get_stats(&mailbox);
    VerifyOrQuit(stats.superseded == 1 && stats.rejected == 2 && stats.taken == 2);

    // Expire the captured lease in the slot. A silent OT renewal while
    // the consumer is delayed takes effect only on the next publication.
    table.Remove(group);
    SuccessOrQuit(table.Add(group, ot::TimeMilli(now + 1000)));
    capture(true, primary);
    SuccessOrQuit(table.Add(group, ot::TimeMilli(now + 10000)));
    now += 1000;
    probe(MCAST_LINK_ETHERNET, 7, MCAST_DENY_NO_LISTENER);
    VerifyOrQuit(rx.stats.transit_expired == 1 && table.Has(group));
    probe(MCAST_LINK_THREAD, 8, MCAST_ALLOW);
    capture(true, primary);
    probe(MCAST_LINK_ETHERNET, 7, MCAST_ALLOW);

    // A complete table that exceeds tracker capacity must close both
    // directions. Removing the extra registration recovers without MLD.
    SuccessOrQuit(table.Add(other, ot::TimeMilli(now + 10000)));
    capture(true, primary);
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_ERR_FULL && !present(group) && !present(other));
    probe(MCAST_LINK_THREAD, 9, MCAST_DENY_DISABLED);
    probe(MCAST_LINK_ETHERNET, 10, MCAST_DENY_DISABLED);
    table.Remove(other);
    capture(true, primary);
    probe(MCAST_LINK_THREAD, 9, MCAST_ALLOW);
    probe(MCAST_LINK_ETHERNET, 10, MCAST_ALLOW);
    now += 2000;
    probe(MCAST_LINK_THREAD, 11, MCAST_DENY_NO_LISTENER);
    probe(MCAST_LINK_ETHERNET, 12, MCAST_ALLOW);
    capture(true, primary);
    now += LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS + 1;
    join();
    VerifyOrQuit(receive() == LISTENER_SNAPSHOT_ERR_STALE && !present(group));
    probe(MCAST_LINK_THREAD, 11, MCAST_DENY_DISABLED);
    capture(true, primary);
    probe(MCAST_LINK_THREAD, 11, MCAST_ALLOW);
    probe(MCAST_LINK_ETHERNET, 13, MCAST_ALLOW);
    puts("PASS  BBR mailbox rejects late tables and recovers after demotion, expiry and overflow");
    mcast_set_enabled(&tracker, false);
    puts("PASS  simulated BBR and MLDv2 gate UDP in both directions across detach, expiry and silence");
    table.Clear();
    testFreeInstance(instance);
    puts("PASS  OpenThread BBR subscriptions, silent renewal, expiry and role loss");
}
