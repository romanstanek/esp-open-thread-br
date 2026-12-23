// Nexus stores the originating Instance in mHandle before platform Open.
// Only the DUT uses the single global ESP adapter. The other simulated
// border router must retain its own Nexus backbone sockets.
#include <openthread/platform/udp.h>

static otInstance *owner;
extern "C" void mlr_set_owner(otInstance *instance) { owner = instance; }

#define DISPATCH(op, arguments, ...)                                                           \
    extern "C" decltype(otPlatUdp##op) openbrUdp##op;                                         \
    extern "C" otError meshUdp##op arguments                                                   \
    {                                                                                           \
        return (socket->mHandle == owner ? openbrUdp##op : otPlatUdp##op)(__VA_ARGS__);         \
    }

DISPATCH(Socket, (otUdpSocket *socket), socket)
DISPATCH(Close, (otUdpSocket *socket), socket)
DISPATCH(Bind, (otUdpSocket *socket), socket)
DISPATCH(BindToNetif, (otUdpSocket *socket, otNetifIdentifier id), socket, id)
DISPATCH(Connect, (otUdpSocket *socket), socket)
DISPATCH(Send, (otUdpSocket *socket, otMessage *message, const otMessageInfo *info), socket, message, info)
DISPATCH(JoinMulticastGroup, (otUdpSocket *socket, otNetifIdentifier id, const otIp6Address *address), socket, id, address)
DISPATCH(LeaveMulticastGroup, (otUdpSocket *socket, otNetifIdentifier id, const otIp6Address *address), socket, id, address)
