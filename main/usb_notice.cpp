// Observe a fresh reset notification without consuming bytes from Spinel.
#include "usb_notice.h"
#include "usb_rcp_transport.h"
#include "lib/hdlc/hdlc.hpp"
#include "lib/spinel/spinel.h"

namespace {
enum class Notice { Idle, Waiting, Seen };
Notice notice = Notice::Idle;
ot::Hdlc::Decoder decoder;
// Four single-byte Spinel fields plus the FCS removed by the HDLC decoder.
ot::Spinel::FrameBuffer<6> frame;

void decoded(void *, otError error)
{
    const uint8_t *p = frame.GetFrame();
    if (error == OT_ERROR_NONE && frame.GetLength() == 4 &&
        p[0] == SPINEL_HEADER_FLAG && p[1] == SPINEL_CMD_PROP_VALUE_IS &&
        p[2] == SPINEL_PROP_LAST_STATUS &&
        p[3] >= SPINEL_STATUS_RESET__BEGIN && p[3] < SPINEL_STATUS_RESET__END)
        notice = Notice::Seen;
    frame.Clear();
}
} // namespace

void lab_usb_notice_begin(void)
{
    notice = Notice::Waiting;
    frame.Clear();
    decoder.Reset();
    decoder.Init(frame, decoded, nullptr);
}

bool lab_usb_notice_seen(void)
{
    return notice == Notice::Seen;
}

esp_err_t lab_usb_rx(void *buf, size_t length, size_t *received)
{
    esp_err_t err = usb_rcp_transport_rx(buf, length, received);
    if (notice == Notice::Waiting && err == ESP_OK && *received <= length && *received <= UINT16_MAX)
        decoder.Decode(static_cast<const uint8_t *>(buf), static_cast<uint16_t>(*received));
    return err;
}
