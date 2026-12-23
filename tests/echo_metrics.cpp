// Exercise the firmware observer with the actual pinned ICMP dispatcher.
#include "platform/nexus_core.hpp"
#include "platform/nexus_node.hpp"
#include "../main/echo_metrics.h"

using namespace ot;
using namespace ot::Nexus;

int main(void)
{
    lab_echo_metrics left{}, right{};
    Core sim;
    Node &a = sim.CreateNode(), &b = sim.CreateNode();
    sim.AdvanceTime(0);
    SuccessOrQuit(lab_echo_register(&a.GetInstance(), &left));
    SuccessOrQuit(lab_echo_register(&b.GetInstance(), &right));
    a.Form();
    sim.AdvanceTime(15000);
    b.Join(a, Node::kAsFtd);
    sim.AdvanceTime(30000);
    VerifyOrQuit(b.Get<Mle::Mle>().IsAttached());
    for (unsigned i = 0; i < 10; i++) {
        a.SendEchoRequest(b.Get<Mle::Mle>().GetMeshLocalEid(), 100 + i, 32, 64);
        sim.AdvanceTime(1000);
        b.SendEchoRequest(a.Get<Mle::Mle>().GetMeshLocalEid(), 200 + i, 32, 64);
        sim.AdvanceTime(1000);
    }
    for (unsigned size : {8, 31, 33, 1232}) {
        a.SendEchoRequest(b.Get<Mle::Mle>().GetMeshLocalEid(), 300 + size, size, 64);
        sim.AdvanceTime(2000);
    }
    VerifyOrQuit(left.requests == 10 && left.replies == 10 && right.requests == 10 && right.replies == 10);
    otIcmp6SetEchoMode(&b.GetInstance(), OT_ICMP6_ECHO_HANDLER_DISABLED);
    a.SendEchoRequest(b.Get<Mle::Mle>().GetMeshLocalEid(), 400, 32, 64);
    sim.AdvanceTime(2000);
    VerifyOrQuit(right.requests == 11 && left.replies == 10);
    puts("PASS  local 32-byte echo counters separate receipt from a missing reply");
    return 0;
}
