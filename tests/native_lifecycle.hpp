#pragma once

// Capture both stacks at the router's in-memory Ethernet boundary.
// Use the service type and labels from the wired reverse-discovery trial.
static void ReverseLifecycle(const char *address, bool silent = false)
{
    constexpr char host[] = "obr-09ab12ef";
    constexpr char desk[] = "desk-09ab12ef";
    constexpr char lamp[] = "lamp-09ab12ef";
    static constexpr char type[] = "_obrbench._udp";
    auto mark = [](const char *phase) {
        if (!publisher) printf("MARK %s %u\n", phase, unsigned(otPlatAlarmMilliGetNow()));
        Tick(100);
    };
    auto browse = [&](const char *instance, unsigned port, const char *txt) {
        static constexpr char service[] = "_obrbench._udp.default.service.arpa.";
        if (!publisher) BeginBrowse(sNativeBrowse, service);
        Tick(8000);
        if (!publisher) {
            CheckBrowse(instance, host, port, address, txt, 240);
            VerifyOrQuit(!otDnssdGetNextQuery(sInstance, nullptr));
        }
        if (!instance) return;
        NativeBrowseResult direct{};
        if (!publisher) {
            auto callback = [](otError error, const otDnsServiceResponse *answer, void *context) {
                auto &r = *static_cast<NativeBrowseResult *>(context);
                VerifyOrQuit(++r.callbacks == 1);
                SuccessOrQuit(error);
                char name[128];
                SuccessOrQuit(otDnsServiceResponseGetServiceName(answer, r.label, sizeof(r.label),
                                                                 name, sizeof(name)));
                VerifyOrQuit(StringMatch(name, service));
                ReadServiceInfo(answer, r);
            };
            SuccessOrQuit(otDnsClientResolveServiceAndHostAddress(sInstance, instance, service,
                                                                  callback, &direct, nullptr));
        }
        Tick(8000);
        if (!publisher) CheckBrowse(instance, host, port, address, txt, 240, direct);
    };

    if (!publisher) lab_srp_mdns_stop(sInstance);
    Tick(5000);
    if (!publisher) {
        VerifyOrQuit(!listening && !otMdnsIsEnabled(sInstance));
        if (!silent) Start();
        printf("LAN_ADDRESS %s\n", address);
    }
    VerifyOrQuit(listening == (publisher || !silent) && !isolated && !tracing && !printer.owner);
    tracing = true;
    if (publisher) Publish(desk, host, 12345, address, "v=1", 60, type);
    Tick(10000);
    if (silent) {
        if (publisher) CheckPublished();
        const unsigned before = sentQueries;
        mark("disabled");
        browse(nullptr, 0, nullptr);
        if (!publisher) {
            VerifyOrQuit(!listening && !otMdnsIsEnabled(sInstance) && sentQueries == before);
            // With the discovery proxy disabled the Thread server returns
            // NXDOMAIN even while the publisher is live on Ethernet.
            VerifyOrQuit(sNativeBrowse.error == kErrorNotFound);
            printf("MARK disabled_done %u\n", unsigned(sNativeBrowse.completed));
            Start();
        }
        Tick(1000);
    }
    mark("desk");
    browse(desk, 12345, "v=1");
    mark("update");
    if (publisher) Publish(desk, host, 12345, address, "v=3", 60, type);
    Tick(10000);
    mark("updated");
    browse(desk, 12345, "v=3");
    mark("rename");
    if (publisher) {
        // Keep the host registered across the service rename.
        CheckPublished();
        SuccessOrQuit(otMdnsUnregisterService(sInstance, &printer.service));
        printer.owner = nullptr;
        Publish(lamp, host, 12346, address, "v=2", 240, type);
    }
    Tick(70000);
    mark("lamp");
    browse(lamp, 12346, "v=2");
    mark(silent ? "isolate" : "remove");
    if (silent) isolated = true;
    else if (publisher) Withdraw();
    Tick(245000);
    mark("empty");
    browse(nullptr, 0, nullptr);
    if (!publisher) {
        VerifyOrQuit(listening && sNativeBrowse.error == kErrorNone);
        printf("MARK done %u\n", unsigned(sNativeBrowse.completed));
        printf("TRACE_END %u\n", unsigned(otPlatAlarmMilliGetNow()));
    }
    tracing = false;
    if (silent) {
        // Keep the publisher alive and silent through the last callback.
        // Its cleanup goodbyes belong outside the measured interval.
        isolated = false;
        if (publisher) Withdraw();
        Tick(5000);
    }
}
