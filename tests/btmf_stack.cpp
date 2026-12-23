#include <mutex>
#include "test_platform.h"
#include "test_util.h"
#include "instance/instance.hpp"

using namespace ot;
extern "C" void stack_cycle(otInstance *, void (*)(void), unsigned);
static Instance *instance;

static void Post()
{
    auto &agent = instance->Get<BackboneRouter::BackboneTmfAgent>();
    auto message = agent.AllocateAndInitNonConfirmablePostMessage(kUriBackboneMlr);
    VerifyOrQuit(message != nullptr);
    Ip6::MessageInfo info;
    info.SetPeerAddr(instance->Get<BackboneRouter::Local>().GetAllNetworkBackboneRoutersAddress());
    info.SetPeerPort(BackboneRouter::kBackboneUdpPort);
    info.SetHopLimit(1);
    info.SetIsHostInterface(true);
    SuccessOrQuit(agent.SendMessage(message.PassOwnership(), info));
}

int main()
{
    instance = testInitInstance();
    VerifyOrQuit(instance);
    for (unsigned i = 0; i < 2; i++) stack_cycle(instance, Post, i);
    testFreeInstance(instance);
    puts("PASS  OpenThread CoAP through Backbone TMF and lwIP across restart");
}
