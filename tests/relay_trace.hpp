// Included inside namespace ot. The isolated fixture sends one echo per second.
// Bind the exact forwarded message to its ICMP ID until direct TX finalization.
namespace RelayTrace {
inline const Message *pending;
inline uint16_t id, owner;

inline uint16_t Receive(const Ip6::Headers &headers, uint16_t node, uint16_t from, uint16_t dest,
                        uint16_t prior, uint16_t next, Error error)
{
    if (!headers.IsIcmp6() || headers.GetIcmpHeader().GetType() != Ip6::Icmp6Header::kTypeEchoReply) return 0;
    const auto &icmp = headers.GetIcmpHeader();
    if (!icmp.GetId()) abort();
    printf("forward id=%u node=%04x from=%04x dest=%04x prior=%04x next=%04x result=%s\n",
           icmp.GetId(), node, from, dest, prior, next, ErrorToString(error));
    return icmp.GetId();
}

inline void Queue(const Message &message, uint16_t echoId, uint16_t node)
{
    if (!echoId) return;
    if (pending) abort();
    pending = &message;
    id = echoId;
    owner = node;
}

inline void Done(const Message &message, Error error, const Mac::Address *dest)
{
    if (&message != pending) return;
    printf("finish id=%u node=%04x mac=%04x result=%s\n", id, owner,
           dest && dest->IsShort() ? dest->GetShort() : Mle::kInvalidRloc16, ErrorToString(error));
    pending = nullptr;
    id = 0;
}
} // namespace RelayTrace
