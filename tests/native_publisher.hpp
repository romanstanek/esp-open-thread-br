#pragma once

#include <string.h>
#include <openthread/ip6.h>
#include <openthread/mdns.h>

// One simulated Ethernet printer. Keep every pointer passed to the native
// responder valid through probing, updates and withdrawal.
static struct
{
    otInstance *owner;
    otMdnsHost host;
    otMdnsService service;
    otIp6Address address;
    char hostName[64];
    char instanceName[64];
    const char *subtype;
    uint8_t txt[256];
    otMdnsRequestId hostId;
    bool hostReady;
    bool serviceReady;
} printer;

static void PrinterRegistered(otInstance *ot, otMdnsRequestId id, otError error)
{
    VerifyOrQuit(ot == printer.owner && error == OT_ERROR_NONE);
    VerifyOrQuit(id == printer.hostId || id == printer.hostId + 1);
    bool &ready = id == printer.hostId ? printer.hostReady : printer.serviceReady;
    VerifyOrQuit(!ready);
    ready = true;
}

static void CheckPublished(void)
{
    VerifyOrQuit(printer.owner == sInstance && printer.serviceReady &&
                 (printer.host.mAddressesLength != 0) == printer.hostReady);
}

static void Withdraw(void)
{
    CheckPublished();
    SuccessOrQuit(otMdnsUnregisterService(sInstance, &printer.service));
    if (printer.hostReady) SuccessOrQuit(otMdnsUnregisterHost(sInstance, &printer.host));
    printer.owner = nullptr;
    printer.hostReady = printer.serviceReady = false;
}

static void Publish(const char *instance, const char *host, uint16_t port, const char *address,
                    const char *txt, unsigned ttl, const char *type = "_printer._tcp",
                    const char *subtype = nullptr)
{
    VerifyOrQuit(instance && *instance && host && *host && port && txt);
    const size_t length = strlen(txt);
    VerifyOrQuit(strlen(instance) < sizeof(printer.instanceName) && strlen(host) < sizeof(printer.hostName));
    VerifyOrQuit(length < sizeof(printer.txt));

    if (printer.owner) {
        CheckPublished();
        // Same-name updates exercise the native responder's update path.
        if (strcmp(instance, printer.instanceName) || strcmp(host, printer.hostName)) Withdraw();
    }

    printer.owner = sInstance;
    printer.hostId += 2;
    printer.hostReady = printer.serviceReady = false;
    strcpy(printer.instanceName, instance);
    strcpy(printer.hostName, host);
    if (address) SuccessOrQuit(otIp6AddressFromString(address, &printer.address));
    printer.txt[0] = static_cast<uint8_t>(length);
    memcpy(printer.txt + 1, txt, length);

    printer.host.mHostName = printer.hostName;
    printer.host.mAddresses = &printer.address;
    printer.host.mAddressesLength = address ? 1 : 0;
    printer.host.mTtl = ttl;
    printer.service.mHostName = printer.hostName;
    printer.service.mServiceInstance = printer.instanceName;
    printer.service.mServiceType = type;
    printer.subtype = subtype;
    printer.service.mSubTypeLabels = subtype ? &printer.subtype : nullptr;
    printer.service.mSubTypeLabelsLength = subtype ? 1 : 0;
    printer.service.mPort = port;
    printer.service.mTxtData = printer.txt;
    printer.service.mTxtDataLength = static_cast<uint16_t>(length + 1);
    printer.service.mTtl = ttl;

    if (address) SuccessOrQuit(otMdnsRegisterHost(sInstance, &printer.host, printer.hostId, PrinterRegistered));
    SuccessOrQuit(otMdnsRegisterService(sInstance, &printer.service, printer.hostId + 1, PrinterRegistered));
}
