// RA/RIO inspection, withdrawal status, initial-RA gating and RIO timing.
// Included only by main/infra.c.

static atomic_uint rio64_positive, rio64_zero, rio64_rejected, rio64_failed;
enum { RIO_POSITIVE = 1, RIO_ZERO = 2 };

// Count each lifetime class at most once per all-nodes RA. A renumbering
// RA can carry both. These observations never authorize a withdrawal.
// Track positive lifetimes for every RIO independently of the /64
// counters. The stop path must never extend a route via extra options.
static uint8_t rio64_classes(const uint8_t *data, unsigned len, bool *positive)
{
    *positive = false;
    if (len < 16 || data[0] != 134 || data[1]) return 0;
    uint8_t classes = 0;
    for (unsigned pos = 16; pos < len;) {
        unsigned size = len - pos >= 2 ? 8u * data[pos + 1] : 0;
        if (!size || size > len - pos) return 0;
        if (data[pos] == 24) {
            bool live = memcmp(data + pos + 4, (uint8_t[4]){0}, 4) != 0;
            if (live) *positive = true;
            if ((size == 16 || size == 24) && data[pos + 2] == 64 && (data[pos + 3] & 0x18) != 0x10)
                classes |= live ? RIO_POSITIVE : RIO_ZERO;
        }
        pos += size;
    }
    return classes;
}

// Only an explicit stop observes the pinned manager's synchronous final RA.
// The low bits describe the result. A new arm retires outstanding callbacks.
enum { RA_NONE, RA_MISSING, RA_ENQUEUE_FAILED, RA_QUEUED, RA_OUTPUT_FAILED, RA_SENT, RA_MASK = 7 };
static atomic_uint withdrawal_ra;
static struct {
    bool active, known;
    otIp6Prefix omr;
} withdrawing; // OT lock, only during synchronous manager shutdown
enum { CLEANUP_NONE, CLEANUP_OK, CLEANUP_FAILED };
static atomic_uint withdrawal_cleanup;

static void begin_withdrawal_status(unsigned status)
{
    // OT owns the attempt number. A concurrent lwIP completion can
    // change only its low result bits and must match the whole token.
    unsigned next = (atomic_load(&withdrawal_ra) | RA_MASK) + 1u;
    atomic_store(&withdrawal_ra, next | status);
}

static bool invalidating_ra(const uint8_t *data, unsigned len, const otIp6Prefix *omr)
{
    if (len < 16 || data[0] != 134 || data[1]) return false;
    bool found = false;
    for (unsigned pos = 16; pos < len;) {
        unsigned size = len - pos >= 2 ? 8u * data[pos + 1] : 0;
        if (!size || size > len - pos) return false;
        if (data[pos] == 24) { // Route Information Option, RFC 4191
            if (size > 24 || data[pos + 2] > (size - 8u) * 8u || (data[pos + 3] & 0x18) == 0x10 ||
                memcmp(data + pos + 4, (uint8_t[4]){0}, 4)) return false;
            // Stop() invalidates every previously advertised prefix, including
            // deprecating routes. Only the current OMR proves its own withdrawal.
            if (!omr->mLength || (data[pos + 2] == 64 &&
                !memcmp(data + pos + 8, omr->mPrefix.mFields.m8, 8))) found = true;
        }
        pos += size;
    }
    return found;
}

#ifdef LAB_BTMF
// Odd while waiting for local output. Only the OT lock holder starts or
// retires a generation. The TCP/IP thread may clear its pending bit.
static atomic_uint initial_ra;
static bool initial_sample_requested; // OT lock, once per manager lifetime
// The callback schedules policy evaluation on the current instance. It
// retains neither the routing manager nor a prebuilt advertisement.
static void (*initial_retry)(otInstance *);
static otInstance *initial_owner;

void lab_initial_ra_defer(otInstance *ot, void (*retry)(otInstance *))
{
    if (stopping_manager || lab_initial_ra_unconfirmed(ot)) return;
    initial_owner = ot;
    initial_retry = retry;
}

static void clear_initial_retry(void)
{
    initial_retry = NULL;
    initial_owner = NULL;
}

bool lab_initial_ra_unconfirmed(otInstance *ot)
{
    (void)ot;
    return (atomic_load(&initial_ra) & 1u) != 0;
}

void lab_initial_ra_reset(otInstance *ot)
{
    (void)ot;
    clear_initial_retry();
    initial_sample_requested = false;
    atomic_store(&initial_ra, (atomic_load(&initial_ra) & ~1u) + 2u);
}

static bool retired_ra(const struct nd_message *msg)
{
    // Confirmation can clear the pending bit while another advertisement
    // from the same manager (possibly with withdrawals) is still queued.
    return msg->initial_ra && ((msg->initial_ra ^ atomic_load(&initial_ra)) & ~1u);
}
#endif

enum { ND_UNBOUND, ND_STARTUP, ND_INSTALLED, ND_STOPPED };

// TCP/IP thread only. An initial advertisement can cross the first
// installation, but every positive RIO must then describe its OMR.
static bool startup_output_allowed(const struct nd_message *msg)
{
    unsigned changes = lab_discovery_epoch() - msg->route_epoch;
    if (!lab_auto_ready()) return changes == 0;
    // Zero is possible if enqueue sampled the epoch in the middle of
    // installation, before the new routes were marked ready.
    if (changes > 1) return false;
    bool found = false;
    for (unsigned pos = 16; pos < msg->length;) {
        const uint8_t *opt = msg->data + pos;
        unsigned size = msg->length - pos >= 2 ? 8u * opt[1] : 0;
        if (!size || size > msg->length - pos) return false;
        if (opt[0] == 24 && memcmp(opt + 4, (uint8_t[4]){0}, 4)) {
            if ((size != 16 && size != 24) || opt[2] != 64 || (opt[3] & 0x18) == 0x10 ||
                lab_route(opt + 8) != THREAD) return false;
            found = true;
        }
        pos += size;
    }
    return found;
}

static bool route_output_allowed(const struct nd_message *msg)
{
#ifdef LAB_BTMF
    if (retired_ra(msg)) return false;
#endif
    switch (msg->route_guard) {
    case ND_UNBOUND: return true;
    case ND_STARTUP: return startup_output_allowed(msg);
    case ND_INSTALLED: return lab_auto_ready() && msg->route_epoch == lab_discovery_epoch();
    case ND_STOPPED: return !lab_auto_ready();
    default: return false;
    }
}

// TCP/IP thread only. Match a successful all-nodes /64 advertisement
// to one installation, including the interval before DAD completes.
// Only boot-relative times and the route epoch leave the device.
struct rio_report {
    unsigned epoch;
    int64_t installed_us, advertised_us, now_us;
};

static struct {
    struct rio_report report;
    unsigned session;
    uint8_t prefix[8];
} rio_clock;

// rio64_classes already validated all option boundaries for these packets.
static const uint8_t *next_rio64(const struct nd_message *msg, unsigned *pos, bool *live)
{
    while (*pos < msg->length) {
        const uint8_t *opt = msg->data + *pos;
        unsigned size = msg->length - *pos >= 2 ? 8u * opt[1] : 0;
        if (!size || size > msg->length - *pos) return NULL;
        *pos += size;
        if (opt[0] != 24 || (size != 16 && size != 24) || opt[2] != 64 || (opt[3] & 0x18) == 0x10)
            continue;
        *live = memcmp(opt + 4, (uint8_t[4]){0}, 4) != 0;
        return opt + 8;
    }
    return NULL;
}

static void observe_rio(const struct nd_message *msg)
{
#ifdef LAB_BTMF
    if (retired_ra(msg)) return;
#endif
    int64_t sent_us = esp_timer_get_time();
    unsigned epoch = lab_discovery_epoch();
    if (msg->session != lab_generation()) return;
    if (rio_clock.session != msg->session || rio_clock.report.epoch != epoch) {
        rio_clock.session = msg->session;
        rio_clock.report = (struct rio_report){.epoch = epoch};
    }
    const uint8_t *candidate = NULL, *prefix;
    bool ambiguous = false, live;
    unsigned pos = 16;
    while ((prefix = next_rio64(msg, &pos, &live))) {
        if (lab_auto_ready() && lab_route(prefix) != THREAD) continue;
        if (!live) {
            if (!memcmp(prefix, rio_clock.prefix, 8)) rio_clock.report.advertised_us = 0;
        } else {
            if (candidate && memcmp(candidate, prefix, 8)) ambiguous = true;
            candidate = prefix;
        }
    }
    // A zero for a retiring prefix is normal. Conflicting lifetimes
    // for the same prefix cannot prove a usable advertisement.
    if (candidate && (msg->rio64 & RIO_ZERO)) {
        pos = 16;
        while ((prefix = next_rio64(msg, &pos, &live)))
            if (!live && !memcmp(candidate, prefix, 8)) ambiguous = true;
    }
#ifdef LAB_BTMF
    // A restart can reuse both prefixes and even the same route epoch.
    // Confirm the local send independently of any older timing pair.
    unsigned pending = msg->initial_ra;
    if (pending && candidate && !ambiguous && lab_auto_ready() && msg->route_epoch == epoch &&
        msg->link_epoch == lab_link_epoch() && lab_route(candidate) == THREAD) {
        unsigned confirmed = pending & ~1u;
        atomic_compare_exchange_strong(&initial_ra, &pending, confirmed);
    }
#endif
    if (ambiguous) {
        rio_clock.report.advertised_us = 0;
    } else if (candidate && (!rio_clock.report.advertised_us || memcmp(candidate, rio_clock.prefix, 8))) {
        memcpy(rio_clock.prefix, candidate, 8);
        rio_clock.report.advertised_us = sent_us;
        // Discovery may have just produced the missing on-link prefix.
        // Request a fresh locked sample instead of waiting up to 500 ms.
        // A full queue already wakes the worker. DAD still gates transit.
        if (!lab_auto_ready() && lab_enabled()) {
            struct pending_nd wake = {0};
            xQueueSend(rx, &wake, 0);
        }
    }
}

static void rio_installed(unsigned session, const uint8_t *mesh)
{
    unsigned epoch = lab_discovery_epoch();
    if (session != rio_clock.session || rio_clock.report.installed_us ||
        epoch != rio_clock.report.epoch + 1 || memcmp(mesh, rio_clock.prefix, 8))
        rio_clock.report.advertised_us = 0;
    rio_clock.session = session;
    rio_clock.report.epoch = epoch;
    rio_clock.report.installed_us = esp_timer_get_time();
}

static void read_rio(void *arg)
{
    struct rio_report *out = arg;
    *out = (struct rio_report){0};
    if (!lab_auto_ready() || !lab_enabled() || !rio_clock.report.advertised_us ||
        !rio_clock.report.installed_us || lab_route(rio_clock.prefix) != THREAD ||
        rio_clock.session != lab_generation() || rio_clock.report.epoch != lab_discovery_epoch()) return;
    *out = rio_clock.report;
    out->now_us = esp_timer_get_time();
}

bool infra_rio_status(void)
{
    struct rio_report r;
    if (tcpip_callback_wait(read_rio, &r) != ERR_OK || !r.now_us || r.epoch != lab_discovery_epoch())
        return false;
    printf("rio epoch=%u installed_us=%lld advertised_us=%lld now_us=%lld\n", r.epoch,
           (long long)r.installed_us, (long long)r.advertised_us, (long long)r.now_us);
    return true;
}
