#include <openthread/platform/alarm-milli.h>
#include "test_platform.h"
#include "test_util.h"
#include "backbone_router/multicast_listeners_table.hpp"
#include "instance/instance.hpp"
extern "C" {
#include "bbr_observer.h"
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
    testFreeInstance(instance);
    puts("PASS  OpenThread BBR subscriptions, silent renewal, expiry and role loss");
}
