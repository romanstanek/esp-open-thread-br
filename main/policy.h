#pragma once
#include <stddef.h>
#include <stdint.h>

enum link { OTHER, ETHERNET, THREAD };
extern const uint8_t ethernet_router[16];
extern const uint8_t ethernet_host[16];
extern const uint8_t thread_prefix[8];

// Volatile opt-in for the fixed manual lab only.
void lab_reverse_arm(unsigned session);
void lab_reverse_off(void);
int lab_reverse_enabled(void);
// Automatic mode pins both endpoints. Arm and inspect addresses only on lwIP.
int lab_pair_arm(unsigned session, const uint8_t host[16], const uint8_t peer[16]);
int lab_pair_enabled(void);

// Volatile UDP or TCP unicast between the fixed wired host and a service
// port on Thread /64 peers. Manual lab only, cleared with the session.
enum { SERVICE_TCP = 6, SERVICE_UDP = 17 };
// Grant one protocol and port for this routing session. Ignored in automatic mode.
void lab_service_arm(unsigned session, uint8_t proto, uint16_t port);
// Manual UDP/5540 only. Allow reports for five minutes after each wired request.
void lab_service_arm_reports(unsigned session);
int lab_service_reports_enabled(void);
void lab_service_off(void);
unsigned lab_service_epoch(void); // changes even on a same-port regrant
// Fills proto and port when the current manual session allows a service.
int lab_service_enabled(uint8_t *proto, uint16_t *port);

// Automatic routes only. Install and match on the TCP/IP thread.
// Absolute monotonic milliseconds. No packet extends this authorization.
// Replace the entire grant. A NULL second peer selects one Thread endpoint.
int lab_matter_arm_peers(unsigned session, const uint8_t host[16], uint16_t client_port,
                         const uint8_t peer[16], const uint8_t second[16], uint64_t now);
int lab_matter_arm(unsigned session, const uint8_t host[16], uint16_t client_port,
                   const uint8_t peer[16], uint64_t now);
int lab_matter_enabled(uint64_t now);
// TCP/IP thread only, when a router interface acquires a valid IPv6 address.
void lab_matter_local_address(const uint8_t address[16]);
// Console-safe snapshot. Only the accepted grant count survives revocation.
struct lab_matter_stats {
    unsigned grants, remaining_ms, peers;
};
struct lab_matter_stats lab_matter_stats(uint64_t now);
enum link matter_route(enum link ingress, const uint8_t header[48], size_t total, uint64_t now);

// Once, while forwarding and the automatic worker are both disabled.
void lab_begin_auto(void);
int lab_automatic(void);
int lab_unicast_endpoint(const uint8_t addr[16]);
// Queued withdrawals survive role changes, never Ethernet disconnects.
unsigned lab_link_epoch(void);
// Unlike the link epoch, also fence discovery on route or identity changes.
unsigned lab_discovery_epoch(void);
int lab_auto_ready(void);
void lab_link_down(void);
unsigned lab_generation(void);
unsigned lab_invalidate(void);
// Return 1 only if the worker invalidated this session, never a newer one.
int lab_invalidate_if_current(unsigned session);
// Always fence the unobserved link. Invalidate only the sampled session.
int lab_link_unverified(unsigned session);
// Called only on the lwIP thread. NULL withdraws both automatic routes.
void lab_auto_routes(unsigned epoch, const uint8_t *lan, const uint8_t *mesh);
// TCP/IP thread only. Changes when either installed /64 is replaced.
unsigned lab_prefix_revision(void);
// TCP/IP thread only. Keep manual transit closed until fresh DAD succeeds.
void lab_manual_conflict(int conflict);
enum link lab_route(const void *dest);
// Inspect the fixed IPv6 header and the first eight ICMPv6 bytes.
// Returns the egress link or OTHER when transit is forbidden.
enum link echo_route(enum link ingress, const uint8_t header[48], size_t total);
// Inspect the fixed IPv6 header and the first eight UDP or TCP bytes.
// Wired host to Thread requires the destination port, replies the source port.
// Includes authorized packets that lwIP will reject with an ICMPv6 error.
enum link service_route(enum link ingress, const uint8_t header[48], size_t total, unsigned mtu);
