#pragma once
// lwIP declares the TCP/IP thread API only with an OS. The host test
// supplies a mailbox it can fill, fail and drain by hand.
#include "lwip/err.h"
typedef void (*tcpip_callback_fn)(void *ctx);
err_t tcpip_try_callback(tcpip_callback_fn function, void *ctx);
