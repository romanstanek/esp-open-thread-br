// Bench recorders for the packet path, built only with LAB_DIAG.
// forward.c includes this file once. Every recorder runs on the TCP/IP
// thread, observes packets and never changes a forwarding decision.

// All accesses, including installing and restoring the output callback,
// run on the TCP/IP thread. Keep the serial console out of the packet path.
static struct lab_peer_trace trace;
static unsigned trace_session;
static netif_output_ip6_fn peer_output;

static uint64_t trace_bit(const uint8_t h[48], unsigned size, bool reply)
{
    if (h[0] >> 4 != 6 || h[6] != 58 || h[40] != (reply ? 129 : 128) || h[41] ||
        memcmp(h + 8, reply ? trace.peer : trace.host, 16) ||
        memcmp(h + 24, reply ? trace.host : trace.peer, 16)) return 0;
    unsigned id = (unsigned)h[44] << 8 | h[45];
    unsigned seq = (unsigned)h[46] << 8 | h[47];
    unsigned len = (unsigned)h[4] << 8 | h[5];
    if (!trace.received && !reply) {
        trace.identifier = id;
        trace.payload = len >= 8 ? len - 8 : 0;
    }
    if (id != trace.identifier || seq >= 64 || size != 40 + len ||
        (len != 16 && len != 1240) || len != trace.payload + 8u) {
        trace.conflict = true;
        return 0;
    }
    return UINT64_C(1) << seq;
}

static err_t traced_output(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    uint8_t h[48];
    uint64_t bit = pbuf_copy_partial(p, h, sizeof(h), 0) == sizeof(h) ?
                   trace_bit(h, p->tot_len, true) : 0;
    err_t result = peer_output(out, p, dst);
    if (bit) {
        if (!(trace.received & bit) || ((trace.accepted | trace.failed) & bit)) trace.conflict = true;
        if (result == ERR_OK) trace.accepted |= bit;
        else trace.failed |= bit;
    }
    return result;
}

void lab_peer_control(void *arg)
{
    struct lab_peer_trace *request = arg;
    request->ok = false;
    if (request->start) {
        if (peer_output || !ready(mesh) || !mesh->output_ip6 || lab_enabled() ||
            !lab_unicast_endpoint(request->host) || !lab_unicast_endpoint(request->peer) ||
            !memcmp(request->host, request->peer, 8) || local_destination(mesh, request->host) ||
            !local_destination(mesh, request->peer)) return;
        memset(&trace, 0, sizeof(trace));
        memcpy(trace.host, request->host, 16);
        memcpy(trace.peer, request->peer, 16);
        trace_session = lab_generation();
        peer_output = mesh->output_ip6;
        mesh->output_ip6 = traced_output;
    } else {
        if (!peer_output) return;
        if (mesh->output_ip6 == traced_output) mesh->output_ip6 = peer_output;
        else trace.conflict = true;
        peer_output = NULL;
        if (trace_session != lab_generation() || !ready(mesh) || lab_enabled() ||
            !local_destination(mesh, trace.peer)) trace.conflict = true;
        *request = trace;
        memset(&trace, 0, sizeof(trace));
    }
    request->ok = true;
}

static struct lab_admit_trace admissions;
static struct lab_return_trace returns;

// This observer never moves a packet or changes the admission decision.
// Pin the path even across withdrawal and reinstallation of the same /64.
enum { ADMIT_WINDOW_US = 90000000 };
static unsigned admit_epoch, admit_session, admit_revision, admit_discovery, admit_link;
static uint64_t admit_start_us;

static bool admit_path(const struct lab_admit_trace *t)
{
    if (!lab_enabled() || !lab_auto_ready() || !ready(lan) || !ready(mesh) ||
        !lab_unicast_endpoint(t->host) || !remote_endpoint(t->host) ||
        lab_route(t->host) != ETHERNET || !memcmp(t->peer[0], t->peer[1], 16)) return false;
    for (unsigned i = 0; i < 2; ++i) {
        if (!lab_unicast_endpoint(t->peer[i]) || !remote_endpoint(t->peer[i]) ||
            lab_route(t->peer[i]) != THREAD) return false;
    }
    return admit_epoch == atomic_load(&forwarding_epoch) && admit_session == lab_generation() &&
           admit_revision == lab_prefix_revision() && admit_discovery == lab_discovery_epoch() &&
           admit_link == lab_link_epoch();
}

void lab_admit_control(void *arg)
{
    struct lab_admit_trace *request = arg;
    request->ok = false;
    if (request->start) {
        if (admissions.start || queued) return;
        admit_epoch = atomic_load(&forwarding_epoch);
        admit_session = lab_generation();
        admit_revision = lab_prefix_revision();
        admit_discovery = lab_discovery_epoch();
        admit_link = lab_link_epoch();
        if (!admit_path(request)) return;
        watch_endpoints();
        admissions = (struct lab_admit_trace){.start = true};
        memcpy(admissions.host, request->host, sizeof(admissions.host));
        memcpy(admissions.peer, request->peer, sizeof(admissions.peer));
        admit_start_us = trace_time_us();
    } else {
        if (!admissions.start) return;
        uint64_t elapsed = trace_time_us() - admit_start_us;
        admissions.elapsed_us = elapsed > UINT_MAX ? UINT_MAX : (unsigned)elapsed;
        if (queued || elapsed > ADMIT_WINDOW_US || !admit_path(&admissions)) admissions.conflict = true;
        *request = admissions;
        request->start = false;
        memset(&admissions, 0, sizeof(admissions));
    }
    request->ok = true;
}

static void observe_admission(struct pbuf *p, const uint8_t h[48])
{
    if (admissions.conflict || memcmp(h + 8, admissions.host, 16)) return;
    unsigned i = memcmp(h + 24, admissions.peer[0], 16) != 0;
    if (i && memcmp(h + 24, admissions.peer[1], 16)) return;
    unsigned id = (unsigned)h[44] << 8 | h[45];
    unsigned seq = (unsigned)h[46] << 8 | h[47];
    unsigned payload = p->tot_len - 48;
    if (trace_time_us() - admit_start_us > ADMIT_WINDOW_US || !admit_path(&admissions) ||
        seq >= 64 || (payload != 8 && payload != 1232) || !valid_checksum(p, h) ||
        (admissions.admitted[i] && (admissions.identifier[i] != id || admissions.payload[i] != payload)) ||
        (admissions.admitted[i] & (UINT64_C(1) << seq))) {
        admissions.conflict = true;
        return;
    }
    admissions.identifier[i] = id;
    admissions.payload[i] = payload;
    admissions.admitted[i] |= UINT64_C(1) << seq;
}

// Observe one lab UDP flow before the service decision. A grant can
// change during the trace. A change to either route invalidates it.
static struct lab_report_trace reports;
static unsigned report_epoch, report_session, report_discovery;
static uint64_t report_start_us;
enum { REPORT_WINDOW_US = 30000000 };

static bool report_path(const struct lab_report_trace *t)
{
    return lab_enabled() && lab_auto_ready() && ready(lan) && ready(mesh) &&
           lab_unicast_endpoint(t->host) && lab_unicast_endpoint(t->peer) &&
           remote_endpoint(t->host) && remote_endpoint(t->peer) &&
           lab_route(t->host) == ETHERNET && lab_route(t->peer) == THREAD &&
           report_discovery == lab_discovery_epoch() && report_session == lab_generation() &&
           report_epoch == atomic_load(&forwarding_epoch);
}

void lab_report_control(void *arg)
{
    struct lab_report_trace *request = arg;
    request->ok = false;
    if (request->start) {
        if (reports.start) return;
        report_epoch = atomic_load(&forwarding_epoch);
        report_session = lab_generation();
        // Also catches withdrawal and reinstallation of identical prefixes.
        report_discovery = lab_discovery_epoch();
        if (!report_path(request)) return;
        reports = (struct lab_report_trace){.start = true};
        memcpy(reports.host, request->host, 16);
        memcpy(reports.peer, request->peer, 16);
        report_start_us = trace_time_us();
    } else {
        if (!reports.start) return;
        uint64_t elapsed = trace_time_us() - report_start_us;
        reports.elapsed_us = elapsed > UINT_MAX ? UINT_MAX : (unsigned)elapsed;
        if (elapsed > REPORT_WINDOW_US || !report_path(&reports)) reports.conflict = true;
        *request = reports;
        request->start = false;
        memset(&reports, 0, sizeof(reports));
    }
    request->ok = true;
}

static bool observe_report_udp(struct pbuf *p, const uint8_t h[48])
{
    if (h[6] != SERVICE_UDP || memcmp(h + 8, reports.peer, 16) || memcmp(h + 24, reports.host, 16) ||
        (h[40] << 8 | h[41]) != 5540 || (h[42] << 8 | h[43]) != 49153) return false;
    uint64_t elapsed = trace_time_us() - report_start_us;
    if (elapsed > REPORT_WINDOW_US || !report_path(&reports) || h[0] >> 4 != 6 || h[7] <= 1 ||
        p->tot_len > 1280 || (h[44] << 8 | h[45]) != p->tot_len - 40 ||
        !(h[46] | h[47]) || !valid_checksum(p, h) || reports.seen == UINT_MAX) {
        reports.conflict = true;
        return false;
    }
    if (!reports.seen) reports.first_us = (unsigned)elapsed;
    reports.seen++;
    return true;
}

// The console reaches these fields only through a TCP/IP callback. A
// request may have entered the other gateway, so learn the stream from
// the first rejected reply, independently of any Ethernet observations.
static struct lab_drop_trace drops;
static unsigned drop_session, drop_epoch;

void lab_drop_control(void *arg)
{
    struct lab_drop_trace *request = arg;
    request->ok = false;
    if (request->start) {
        unsigned epoch = atomic_load(&forwarding_epoch);
        unsigned session = lab_generation();
        if (drops.start || returns.start || peer_output || !lab_enabled() || !ready(lan) || !ready(mesh) ||
            !lab_unicast_endpoint(request->host) || !lab_unicast_endpoint(request->peer) ||
            !remote_endpoint(request->host) || !remote_endpoint(request->peer) ||
            lab_route(request->host) != ETHERNET || lab_route(request->peer) != THREAD ||
            epoch != atomic_load(&forwarding_epoch) || session != lab_generation()) return;
        drop_epoch = epoch;
        drop_session = session;
        drops = (struct lab_drop_trace){.start = true};
        memcpy(drops.host, request->host, 16);
        memcpy(drops.peer, request->peer, 16);
    } else {
        if (!drops.start) return;
        if (lab_enabled() || lab_generation() != drop_session + 1 ||
            atomic_load(&stop_session) != drop_session ||
            atomic_load(&forwarding_epoch) != drop_epoch + 1) drops.conflict = true;
        *request = drops;
        request->start = false;
        memset(&drops, 0, sizeof(drops));
    }
    request->ok = true;
}

static void observe_drop(struct pbuf *p, const uint8_t h[48])
{
    if (h[0] >> 4 != 6 || h[6] != 58 || h[40] != 129 || h[41] ||
        memcmp(h + 8, drops.peer, 16) || memcmp(h + 24, drops.host, 16)) return;
    uint64_t delay = trace_time_us() - atomic_load(&stop_us);
    unsigned id = (unsigned)h[44] << 8 | h[45];
    unsigned seq = (unsigned)h[46] << 8 | h[47];
    unsigned payload = p->tot_len - 48;
    if (atomic_load(&forwarding_epoch) != drop_epoch + 1 || delay > UINT_MAX ||
        h[7] <= 1 || seq >= 64 || (payload != 8 && payload != 1232) || !valid_checksum(p, h) ||
        (drops.rejected && (drops.identifier != id || drops.payload != payload)) ||
        (drops.rejected & (UINT64_C(1) << seq))) {
        drops.conflict = true;
        return;
    }
    if (!drops.rejected) {
        drops.identifier = id;
        drops.payload = payload;
        drops.first_seq = seq;
        drops.first_us = (unsigned)delay;
    }
    drops.rejected |= UINT64_C(1) << seq;
}

// The active return path may lose its routes without losing the link.
// Keep observing that gap, but never combine different prefix pairs.
// All access, including the temporary Ethernet hook, is on the TCP/IP thread.
static netif_output_ip6_fn return_output;
static unsigned return_session, return_epoch, return_link, return_revision;
static uint64_t return_start_us;

static bool return_current(void)
{
    return lab_enabled() && lab_automatic() && ready(lan) && ready(mesh) &&
           return_session == lab_generation() && return_epoch == atomic_load(&forwarding_epoch) &&
           return_link == lab_link_epoch() && return_revision == lab_prefix_revision() &&
           remote_endpoint(returns.host) && remote_endpoint(returns.peer);
}

static uint64_t return_bit(struct pbuf *p, const uint8_t h[48], bool ingress)
{
    if (h[0] >> 4 != 6 || h[6] != 58 || h[40] != 129 || h[41] ||
        memcmp(h + 8, returns.peer, 16) || memcmp(h + 24, returns.host, 16)) return 0;
    unsigned id = (unsigned)h[44] << 8 | h[45];
    unsigned seq = (unsigned)h[46] << 8 | h[47];
    unsigned payload = p->tot_len - 48;
    if (seq >= 64 || (payload != 8 && payload != 1232) || !valid_checksum(p, h) ||
        (ingress && h[7] <= 1) || !return_current() ||
        trace_time_us() - return_start_us > ADMIT_WINDOW_US ||
        (returns.seen && (returns.identifier != id || returns.payload != payload))) {
        returns.conflict = true;
        return 0;
    }
    uint64_t bit = UINT64_C(1) << seq;
    if (ingress) {
        if (returns.seen & bit) returns.conflict = true;
        returns.identifier = id;
        returns.payload = payload;
        returns.seen |= bit;
    } else if (!(returns.admitted & bit) || ((returns.accepted | returns.failed) & bit)) {
        returns.conflict = true;
    }
    return bit;
}

static err_t traced_return(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    // Count only ip6_forward's submission. ND6 may invoke this callback
    // again with its own destination when a queued packet is released.
    if (ip_current_input_netif() != mesh || dst != ip6_current_dest_addr())
        return return_output(out, p, dst);
    uint8_t h[48];
    uint64_t bit = pbuf_copy_partial(p, h, sizeof(h), 0) == sizeof(h) ? return_bit(p, h, false) : 0;
    err_t result = return_output(out, p, dst);
    if (result == ERR_OK) returns.accepted |= bit;
    else returns.failed |= bit;
    return result;
}

void lab_return_control(void *arg)
{
    struct lab_return_trace *request = arg;
    request->ok = false;
    if (request->start) {
        if (return_output || drops.start || peer_output || !ready(lan) || !lan->output_ip6) return;
        return_session = lab_generation();
        return_epoch = atomic_load(&forwarding_epoch);
        return_link = lab_link_epoch();
        return_revision = lab_prefix_revision();
        returns = (struct lab_return_trace){0};
        memcpy(returns.host, request->host, 16);
        memcpy(returns.peer, request->peer, 16);
        if (!lab_unicast_endpoint(returns.host) || !lab_unicast_endpoint(returns.peer) ||
            !lab_auto_ready() || lab_route(returns.host) != ETHERNET ||
            lab_route(returns.peer) != THREAD || !return_current()) return;
        watch_endpoints();
        return_start_us = trace_time_us();
        returns.start = true;
        return_output = lan->output_ip6;
        lan->output_ip6 = traced_return;
    } else {
        if (!return_output) return;
        if (lan->output_ip6 == traced_return) lan->output_ip6 = return_output;
        else returns.conflict = true;
        return_output = NULL;
        uint64_t elapsed = trace_time_us() - return_start_us;
        returns.elapsed_us = elapsed > UINT_MAX ? UINT_MAX : (unsigned)elapsed;
        if (elapsed > ADMIT_WINDOW_US || !return_current()) returns.conflict = true;
        *request = returns;
        request->start = false;
        returns = (struct lab_return_trace){0};
    }
    request->ok = true;
}

static void diag_address_changed(const uint8_t *address)
{
    if (returns.start && (!memcmp(address, returns.host, 16) || !memcmp(address, returns.peer, 16)))
        returns.conflict = true;
    if (admissions.start && (!memcmp(address, admissions.host, 16) ||
        !memcmp(address, admissions.peer[0], 16) || !memcmp(address, admissions.peer[1], 16)))
        admissions.conflict = true;
}

struct diag_seen {
    uint64_t returning;
    bool observed;
};

static void diag_local(struct netif *in, const uint8_t h[48], unsigned n, struct pbuf *p)
{
    if (peer_output && in == mesh && n == 48) {
        uint64_t bit = trace_bit(h, p->tot_len, false);
        if (trace.received & bit) trace.conflict = true;
        trace.received |= bit;
    }
}

static struct diag_seen diag_ingress(struct pbuf *p, const uint8_t h[48], struct netif *in)
{
    struct diag_seen seen;
    seen.returning = returns.start && in == mesh ? return_bit(p, h, true) : 0;
    seen.observed = reports.start && in == mesh && observe_report_udp(p, h);
    return seen;
}

static void diag_denied(struct pbuf *p, const uint8_t h[48], struct netif *in)
{
    if (drops.start && in == mesh) observe_drop(p, h);
}

static void diag_admitted_echo(struct pbuf *p, const uint8_t h[48])
{
    if (admissions.start) observe_admission(p, h);
}

static void diag_admitted(const struct diag_seen *seen)
{
    if (seen->observed) reports.admitted++;
    if (seen->returning) returns.admitted |= seen->returning;
}
