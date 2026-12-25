// Manual-mode publication, static Ethernet address sync, service/reverse
// grants and worker polling. Included only by main/infra.c.

static bool withdrawal_pending; // OT lock
static struct nd_address manual = { .owned = -1 }; // TCP/IP thread

static void set_published(bool value)
{
    atomic_store(&published, value);
    struct pending_nd wake = {0};
    xQueueSendToFront(rx, &wake, 0); // a full queue already wakes the worker
}

struct manual_sample {
    unsigned session;
    bool duplicate;
};

static void sync_manual(void *arg)
{
    check_ethernet_sockets();
    struct manual_sample *sample = arg;
    // A replacement may have completed while this callback was queued.
    // Associate a consumed duplicate with the publication actually seen.
    unsigned session = sample->session = lab_generation();
    ip6_addr_t address = {0};
    memcpy(address.addr, ethernet_router, 16);
    // Consume the edge only on lwIP so a failed callback cannot lose it.
    // Even a brief disconnect requires fresh DAD for an owned address.
    if (atomic_exchange(&manual_link_lost, false))
        nd_static_address(lan, &manual, NULL);
    bool publishing = atomic_load(&published);
    bool want = link_local_ready(publishing, netif_is_up(lan) && netif_is_link_up(lan));
    // Polling can observe a disconnect before the Ethernet event arrives.
    if (publishing && !want && atomic_load(&manual_ready_session)) lab_link_down();
    static bool warned;
    bool ready = nd_static_address(lan, &manual, want ? &address : NULL);
    // Cancellation can race with address assignment. Never leave a late add.
    if (want && !atomic_load(&published)) {
        nd_static_address(lan, &manual, NULL);
        want = false;
    }
    unsigned previous = atomic_exchange(&manual_ready_session, want && ready ? session + 1 : 0);
    if (want && manual.duplicated) {
        // Close the fixed routes on lwIP before waiting for the OT lock.
        // A later publication still has to pass its own address check.
        lab_manual_conflict(1);
        // A static duplicate never expires in lwIP. Release our slot so
        // the next explicit publish can start a fresh address check.
        nd_static_address(lan, &manual, NULL);
        sample->duplicate = true;
        warned = false;
        return;
    }
    if (want && ready && session == lab_generation()) lab_manual_conflict(0);
    // Carrier may stay up while the address becomes tentative or loses
    // its slot. Fence in-flight grants too. A duplicate instead needs the
    // original generation for the worker's publication cancellation.
    if (want && !ready && previous && previous == session + 1)
        lab_invalidate_if_current(session);
    bool unavailable = want && !ready && manual.owned < 0;
    if (unavailable && !warned) puts("Manual Ethernet address unavailable");
    warned = unavailable;
}

static void withdraw_manual(otInstance *ot, bool remove_route)
{
    lab_disable();
    set_published(false);
#ifdef LAB_BTMF
    lab_btmf_stop(ot);
#endif
#ifdef LAB_SRP_MDNS
    infra_mdns_off(ot);
#endif
#ifdef LAB_SRP
    lab_srp_stop(ot);
#endif
    lab_invalidate();
    otIp6Prefix mesh = { .mLength = 64 }, lan = { .mLength = 64 };
    memcpy(mesh.mPrefix.mFields.m8, thread_prefix, 8);
    memcpy(lan.mPrefix.mFields.m8, ethernet_router, 8);
    otError m = otBorderRouterRemoveOnMeshPrefix(ot, &mesh);
    otError l = remove_route ? otBorderRouterRemoveRoute(ot, &lan) : OT_ERROR_NONE;
    if ((m && m != OT_ERROR_NOT_FOUND) || (l && l != OT_ERROR_NOT_FOUND))
        puts("Manual withdrawal incomplete. Check local Thread network data.");
    // Registration queues an update. It does not confirm delivery to peers.
    withdrawal_pending = !attached(ot) || otBorderRouterRegister(ot) != OT_ERROR_NONE;
    if (withdrawal_pending)
        puts("Manual withdrawal deferred until Thread attaches. Peers may retain old routes.");
    memset(&active, 0, sizeof(active));
}

static bool manual_session(otInstance *ot)
{
    return atomic_load(&published) && lab_enabled() &&
           otThreadGetDeviceRole(ot) == OT_DEVICE_ROLE_LEADER && same_active_dataset(ot, &active);
}

static bool manual_ready(otInstance *ot, unsigned session)
{
    // Never publish implicitly. Recheck identity before granting permission,
    // including when the dataset callback has not yet been dispatched.
    return session + 1 && atomic_load(&manual_ready_session) == session + 1 &&
           manual_session(ot) && session == lab_generation();
}

static bool manual_grant_ready(otInstance *ot, unsigned session)
{
    if (manual_ready(ot, session)) return true;
    lab_reverse_off();
    lab_service_off();
    return false;
}

bool infra_service_on(otInstance *ot, uint8_t proto, uint16_t port)
{
    unsigned session = lab_generation();
    if (!manual_grant_ready(ot, session)) return false;
    lab_service_arm(session, proto, port);
    return lab_service_enabled(NULL, NULL);
}

bool infra_service_reports_on(otInstance *ot)
{
    unsigned session = lab_generation();
    if (!manual_grant_ready(ot, session)) return false;
    lab_service_arm_reports(session);
    return lab_service_reports_enabled();
}

bool infra_reverse_on(otInstance *ot)
{
    unsigned session = lab_generation();
    if (!manual_grant_ready(ot, session)) return false;
    lab_reverse_arm(session);
    return lab_reverse_enabled();
}

static bool manual_candidate(otInstance *ot, otOperationalDatasetTlvs *dataset)
{
    // Automatic policy and its worker remain configured after lab stop.
    // Only reboot can restore the manual forwarding path.
    return !infra_configured() && !armed && lab_role_allowed(otThreadGetDeviceRole(ot), false) &&
           !strcmp(otThreadGetNetworkName(ot), LAB_NAME) &&
           otDatasetGetActiveTlvs(ot, dataset) == OT_ERROR_NONE && dataset->mLength &&
           dataset->mLength <= sizeof(dataset->mTlvs);
}

// Caller holds the OpenThread lock.
static otError publish_manual(otInstance *ot, const otOperationalDatasetTlvs *expected)
{
    bool existing = atomic_load(&published);
    otOperationalDatasetTlvs dataset;
    if (!manual_candidate(ot, &dataset) ||
        (expected && !lab_same_dataset(expected, &dataset)) ||
        (existing && !lab_same_dataset(&active, &dataset))) {
        if (existing) withdraw_manual(ot, true);
        return OT_ERROR_INVALID_STATE;
    }
    // Never expose a transient withdrawal to lwIP on an unchanged publish.
    if (existing) return OT_ERROR_NONE;

    otError worker_error = ensure_worker();
    if (worker_error != OT_ERROR_NONE) return worker_error;

    // A stable SLAAC prefix for the peer and a specific return route.
    // No default route or Ethernet router advertisements.
    otBorderRouterConfig mesh = {
        .mPrefix.mLength = 64, .mStable = true, .mOnMesh = true,
        .mSlaac = true, .mPreferred = true,
    };
    otExternalRouteConfig lan = { .mPrefix.mLength = 64, .mStable = true };
    memcpy(mesh.mPrefix.mPrefix.mFields.m8, thread_prefix, 8);
    memcpy(lan.mPrefix.mPrefix.mFields.m8, ethernet_router, 8);
    otError result = otBorderRouterAddOnMeshPrefix(ot, &mesh);
    if (result != OT_ERROR_NONE) return result;
    result = otBorderRouterAddRoute(ot, &lan);
    bool added_route = result == OT_ERROR_NONE;
    if (added_route) result = otBorderRouterRegister(ot);
    if (result == OT_ERROR_NONE) {
        active = dataset;
        withdrawal_pending = false;
        set_published(true);
        lab_enable();
    } else {
        withdraw_manual(ot, added_route);
    }
    return result;
}

otError infra_start_manual(bool (*start_driver)(void))
{
    if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return OT_ERROR_FAILED;
    otInstance *ot = esp_openthread_get_instance();
    otOperationalDatasetTlvs expected;
    if (start_driver) {
        // Do not advertise even briefly on a failed driver start. Recheck
        // the original Thread identity after the potentially blocking call.
        bool eligible = ot && manual_candidate(ot, &expected);
        esp_openthread_lock_release();
        if (!eligible) return OT_ERROR_INVALID_STATE;
        if (!start_driver()) return OT_ERROR_FAILED;
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return OT_ERROR_FAILED;
        if (esp_openthread_get_instance() != ot) ot = NULL;
    }
    otError err = ot ? publish_manual(ot, start_driver ? &expected : NULL) : OT_ERROR_INVALID_STATE;
    esp_openthread_lock_release();
    return err;
}

static void manual_step(unsigned *poll_ms)
{
    // Reconcile the latest intent on lwIP, including after link recovery
    // or a failed callback. No queued operation carries a stale address.
    unsigned session = lab_generation();
    // A duplicate check consumes the lwIP address. Keep the result
    // until we can withdraw under the OT lock, but never apply it to
    // another publication or a replacement link.
    static bool deferred_duplicate;
    static unsigned duplicate_session;
    struct manual_sample sample = { session, deferred_duplicate && duplicate_session == session };
    deferred_duplicate = false;
    err_t result = sample.duplicate ? ERR_OK : tcpip_callback_wait(sync_manual, &sample);
    session = sample.session;
    bool duplicate = sample.duplicate;
#ifndef LAB_SRP_MDNS
    if (result == ERR_OK && !duplicate) return;
#else
    *poll_ms = 100;
    static bool missed_discovery;
#endif
    bool acquired = esp_openthread_lock_acquire(portMAX_DELAY);
    otInstance *instance = acquired ? esp_openthread_get_instance() : NULL;
    if (!instance) {
        if (atomic_load(&published) && lab_invalidate_if_current(session)) {
            atomic_fetch_add(&apply_failures, 1);
            if (duplicate) {
                deferred_duplicate = true;
                duplicate_session = session + 1;
            }
            if (result != ERR_OK) atomic_store(&manual_link_lost, true);
        }
#ifdef LAB_SRP_MDNS
        missed_discovery = true;
#endif
        if (acquired) esp_openthread_lock_release();
        return;
    }
    if (atomic_load(&published) && session == lab_generation()) {
        if (result != ERR_OK) {
            // A missed sample can hide a bounce. Recheck the address
            // on lwIP before accepting any new grants.
            if (!atomic_exchange(&manual_link_lost, true)) lab_link_down();
            atomic_store(&manual_ready_session, 0);
        } else if (duplicate) {
            withdraw_manual(instance, true);
            puts("Duplicate Ethernet gateway fd5a:33b4:1701:1::1. Manual routing cancelled. "
                 "Resolve the address conflict and run lab publish again.");
        }
    }
#ifdef LAB_SRP_MDNS
    // Ethernet discovery requires the manual gateway to remain ready.
    // Thread-local SRP can continue while Ethernet is unavailable.
    unsigned sampled = lab_generation();
    bool ready = !missed_discovery && manual_ready(instance, sampled);
    if (!ready ||
        (discovery_index && (!lan || discovery_index != netif_get_index(lan))))
        infra_mdns_off(instance);
#ifdef LAB_BTMF
    // Share the locked identity check, but catch a concurrent link edge.
    lab_btmf_poll(instance, ready && sampled == lab_generation());
    lab_group_drain(instance);
#endif
    lab_mdns_lwip_poll(instance);
    if (discovery_index && !lab_srp_mdns_active(instance)) infra_mdns_off(instance);
    missed_discovery = false;
#endif
    esp_openthread_lock_release();
}
