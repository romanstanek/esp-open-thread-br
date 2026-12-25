// Opt-in SRP, native mDNS, discovery follow, Backbone TMF and BBR observer
// coordination for main/infra.c. Included only by main/infra.c.

#ifdef LAB_SRP_MDNS
// The routing worker owns InfraIf in automatic mode. Discovery may only
// borrow it while the same installed prefixes and Thread identity are live.
static unsigned srp_epoch; // OT lock
static bool mdns_required; // only for the current automatic SRP session

bool infra_mdns_required(otInstance *ot)
{
    return mdns_required && infra_configured() && lab_srp_owned(ot);
}

// Worker polls share the identity check from this uninterrupted OT
// lock interval. Explicit grants still perform their own dataset read.
static bool discovery_path_ready(otInstance *ot, unsigned epoch)
{
    return ot && armed && lab_enabled() && lab_auto_ready() && current.up &&
           !atomic_load(&link_lost) && current.link_epoch == lab_link_epoch() &&
           lan && index_lan && index_lan == netif_get_index(lan) &&
           otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING &&
           eligible(ot) && partition.stable && !partition.election_until_ms &&
           partition.id == otThreadGetPartitionId(ot) &&
           !memcmp(&bound, otThreadGetExtendedPanId(ot), sizeof(bound)) &&
           epoch == lab_discovery_epoch();
}

static bool auto_discovery_ready(otInstance *ot, unsigned epoch)
{
    return discovery_path_ready(ot, epoch) && same_active_dataset(ot, &active);
}
#endif

#ifdef LAB_SRP
bool infra_srp_on(otInstance *ot)
{
#ifdef LAB_SRP_MDNS
    if (infra_configured()) {
        follow.state = FOLLOW_OFF;
        unsigned epoch = lab_discovery_epoch();
        if (srp_epoch != epoch) lab_srp_stop(ot);
        if (!lab_srp_owned(ot)) mdns_required = false;
        if (auto_discovery_ready(ot, epoch) && lab_srp_start(ot) &&
            auto_discovery_ready(ot, epoch)) {
            srp_epoch = epoch;
            return true;
        }
        lab_srp_stop(ot);
        return false;
    }
#endif
    if (!manual_session(ot)) {
        lab_srp_stop(ot);
        return false;
    }
    return lab_srp_start(ot);
}
#endif

#ifdef LAB_BTMF
// The backbone socket and SRP server can be started independently.
static unsigned btmf_epoch; // OT lock

bool infra_btmf_on(otInstance *ot)
{
    if (!infra_configured())
        return manual_ready(ot, lab_generation()) && lab_btmf_start(ot, lan);
    unsigned epoch = lab_discovery_epoch();
    if (!auto_discovery_ready(ot, epoch) || !current.count ||
        !lab_btmf_start_auto(ot, lan, current.addr[0].mFields.m8)) return false;
    if (!auto_discovery_ready(ot, epoch)) {
        lab_btmf_stop(ot);
        return false;
    }
    btmf_epoch = epoch;
    return true;
}
#endif

#ifdef LAB_SRP_MDNS
// Both native proxies require a running InfraIf. This is separate from
// enabling the routing manager, which must stay disabled in manual mode.
static uint32_t discovery_index;

void infra_mdns_off(otInstance *ot)
{
    follow.state = FOLLOW_OFF;
    mdns_required = false;
    lab_srp_mdns_stop(ot);
    if (discovery_index && !infra_configured()) {
        if (otPlatInfraIfStateChanged(ot, discovery_index, false) == OT_ERROR_NONE)
            discovery_index = 0;
        else
            puts("Failed to report discovery link down");
    }
}

bool infra_mdns_on(otInstance *ot, bool required)
{
    follow.state = FOLLOW_OFF;
    if (required && !infra_configured()) return false;
    if (infra_configured()) {
        if (!auto_discovery_ready(ot, srp_epoch) || !lab_srp_owned(ot)) {
            lab_srp_stop(ot);
            return false;
        }
        if (current.count && lab_mdns_lwip_bind_auto(lan, index_lan, current.addr[0].mFields.m8) &&
            auto_discovery_ready(ot, srp_epoch) &&
            lab_srp_mdns_start(ot) && auto_discovery_ready(ot, srp_epoch)) {
            mdns_required = required;
            return true;
        }
        infra_mdns_off(ot);
        if (required || !auto_discovery_ready(ot, srp_epoch)) lab_srp_stop(ot);
        return false;
    }
    unsigned session = lab_generation();
    uint32_t index = lan ? netif_get_index(lan) : 0;
    otBorderRoutingState state = otBorderRoutingGetState(ot);
    if (!index || !manual_ready(ot, session) || !lab_srp_owned(ot) ||
        (state != OT_BORDER_ROUTING_STATE_UNINITIALIZED && state != OT_BORDER_ROUTING_STATE_DISABLED))
        goto fail;
    if (discovery_index) {
        if (index == discovery_index && state == OT_BORDER_ROUTING_STATE_DISABLED &&
            lab_srp_mdns_active(ot) && lab_srp_mdns_start(ot) && session == lab_generation()) return true;
        goto fail;
    }
    if (!lab_mdns_lwip_bind(lan, index) || session != lab_generation() ||
        otBorderRoutingInit(ot, index, false) != OT_ERROR_NONE ||
        otBorderRoutingGetState(ot) != OT_BORDER_ROUTING_STATE_DISABLED ||
        !lab_srp_mdns_start(ot) || session != lab_generation()) goto fail;
    discovery_index = index;
    if (otPlatInfraIfStateChanged(ot, index, true) == OT_ERROR_NONE &&
        session == lab_generation() && manual_ready(ot, session)) return true;
fail:
    infra_mdns_off(ot);
    return false;
}
#endif

#ifdef LAB_SRP_MDNS
// inspect() puts the valid slot-zero address first. Keep it across the
// withdrawal, when there is no live mDNS socket to detect replacement.
static otIp6Address follow_link_local;

bool infra_mdns_follow(otInstance *ot)
{
    follow.state = FOLLOW_OFF;
    if (!infra_configured() || !current.count || partition.missing_until_ms || current.session != lab_generation() ||
        !infra_mdns_on(ot, true)) return false;
    follow_link_local = current.addr[0];
    lab_follow_arm(&follow, current.session, current.link_epoch, srp_epoch);
    return true;
}

void infra_mdns_follow_status(void)
{
    if (follow.state != FOLLOW_OFF) printf("mdns_follow=1 pending=%d\n", follow.state == FOLLOW_PENDING);
}

// A route gap, second transition or changed authorization cancels the request.
// Keep the old service withdrawn during the entire qualification interval.
static void poll_follow(otInstance *ot, const struct routes *r)
{
    if (follow.state == FOLLOW_OFF) return;
    unsigned epoch = lab_discovery_epoch();
    bool ready = r && r->valid && !r->waiting && r->session == current.session &&
                 current.count && !memcmp(&follow_link_local, &current.addr[0], sizeof(follow_link_local)) &&
                 r->session == lab_generation() && !partition.missing_until_ms && discovery_path_ready(ot, epoch);
    int64_t now_ms = esp_timer_get_time() / 1000;
    if (ready && (r->omr_swap || follow.state == FOLLOW_PENDING))
        ready = routes_still_current(ot, r, now_ms);
    bool owned = ready && follow.state == FOLLOW_ACTIVE && infra_mdns_required(ot) && lab_srp_mdns_active(ot);
    bool idle = ready && follow.state == FOLLOW_PENDING && lab_srp_follow_untouched(ot) &&
                lab_srp_idle(ot) && lab_srp_mdns_idle(ot);
    // A console can arm follow on the new epoch after apply() installs
    // it but before this worker regains the OT lock. That swap predates
    // the new grant. A second swap while pending still cancels restart.
    bool swap = r && r->omr_swap && !(follow.state == FOLLOW_ACTIVE && follow.epoch == epoch);
    enum lab_follow_action action = lab_follow_step(&follow, now_ms,
        lab_generation(), lab_link_epoch(), epoch, ready, swap, owned, idle);
    if (action == LAB_FOLLOW_WITHDRAW) {
        lab_srp_stop(ot);
        lab_srp_watch_follow(ot);
        mdns_required = false;
        return;
    }
    // The OT binding can be idle while lwIP still owns the old port.
    // Allow asynchronous teardown during qualification, but consume the
    // one-shot grant if teardown has not completed by the restart attempt.
    if (action != LAB_FOLLOW_RESTART || !lab_mdns_lwip_released()) return;
    if (infra_srp_on(ot) && !infra_mdns_follow(ot)) lab_srp_stop(ot);
}

// Run after applying routes, including failed applies. Even an inactive
// socket needs polling to retry a close rejected by a full lwIP mailbox.
static void poll_auto_discovery(otInstance *ot, unsigned *poll_ms, const struct routes *r)
{
    poll_follow(ot, r);
    if (lab_srp_owned(ot) && !discovery_path_ready(ot, srp_epoch)) lab_srp_stop(ot);
    lab_mdns_lwip_poll(ot);
    bool listening = lab_srp_mdns_active(ot);
    if (follow.state == FOLLOW_ACTIVE && !listening) follow.state = FOLLOW_OFF;
    if (ot && mdns_required && !listening) {
        mdns_required = false;
        if (lab_srp_owned(ot)) {
            // An SRP client can keep renewing here indefinitely even if
            // the LAN can no longer discover any of its services.
            lab_srp_stop(ot);
            puts("Withdrew lab SRP after loss of required mDNS");
        }
    }
    if (listening && *poll_ms > 100) *poll_ms = 100;
#ifdef LAB_BTMF
    lab_btmf_poll(ot, lab_btmf_busy() && discovery_path_ready(ot, btmf_epoch));
    lab_group_drain(ot);
    if (lab_btmf_busy() && *poll_ms > 100) *poll_ms = 100;
#endif
}
#endif

#ifdef LAB_BBR
#include "bbr_observer.h"

static atomic_bool observation_queued;

static void consume_observation(void *arg)
{
    lab_mld_service(arg);
    atomic_store(&observation_queued, false);
}

// Worker only. Never hold the OT lock while posting to lwIP. Do not
// enable or change the Backbone Router role as a side effect of polling.
static void observe_thread(void)
{
    static struct bbr_producer producer;
    static uint8_t frame[LISTENER_SNAPSHOT_MAX_LEN];
    static uint64_t next_ms;
    static unsigned previous;
    unsigned session = lab_mld_session();
    if (!session) return;
    uint64_t now = esp_timer_get_time() / 1000;
    if (session == previous && now < next_ms) return;
    previous = session;
    next_ms = now + 1000;
    size_t len = 0;
    if (esp_openthread_lock_acquire(0)) {
        otInstance *ot = esp_openthread_get_instance();
        bool up = ot && attached(ot);
        otBackboneRouterState role = up ? otBackboneRouterGetState(ot) : OT_BACKBONE_ROUTER_STATE_DISABLED;
        bbr_capture(&producer, ot, up, role, esp_timer_get_time() / 1000, frame, sizeof(frame), &len);
        esp_openthread_lock_release();
        lab_mld_post(session, frame, len);
    }
    // A busy OT task still needs a receiver age check. A busy TCP/IP
    // task needs at most one wakeup for the latest complete table.
    if (!atomic_exchange(&observation_queued, true) &&
        tcpip_try_callback(consume_observation, NULL) != ERR_OK)
        atomic_store(&observation_queued, false);
}
#endif
