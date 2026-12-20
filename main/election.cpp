// Build with the pinned OpenThread core. The public C API only exposes
// whole-cache deletion, which drops packets awaiting address resolution.
#include "instance/instance.hpp"

extern "C" void lab_restart_queries(otInstance *instance)
{
    ot::AsCoreType(instance).Get<ot::AddressResolver>().RestartAddressQueries();
}
