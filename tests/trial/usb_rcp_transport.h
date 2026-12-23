#pragma once
#include <stdbool.h>

typedef struct {
    bool ready, fault;
} usb_rcp_link_state_t;
usb_rcp_link_state_t usb_rcp_get_link_state(void);
