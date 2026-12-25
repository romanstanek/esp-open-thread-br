# Observe the ESP Thread netif FIFO without changing SDK message ownership.
function(openbr_echo_queue_glue source output)
    file(SHA256 "${source}" digest)
    if(NOT digest STREQUAL "97a746701ba32df6cb521d72bc2a2a5d4e04ea53084e5958278cea416656401d")
        message(FATAL_ERROR "Review changed ESP OpenThread netif transmit implementation")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    file(READ "${source}" code)

    # The Nexus adapter extracts this same block and both transmit functions.
    # Only the IPv6 and ICMPv6 headers are needed, even on dequeue.
    set(helpers [=[/* OPENBR_ECHO_QUEUE_BEGIN */
extern void lab_echo_queue_record(uint16_t seq, char stage);

static bool lab_echo_queue_header(const uint8_t *p, uint16_t *seq)
{
    static const uint8_t zero[16] = {0};
    if ((p[0] >> 4) != 6 || p[4] != 0 || p[5] != 40 || p[6] != 58 ||
        p[8] == 0xff || p[24] == 0xff || !memcmp(p + 8, zero, 16) || !memcmp(p + 24, zero, 16) ||
        p[40] != 129 || p[41] != 0) {
        return false;
    }
    *seq = ((uint16_t)p[46] << 8) | p[47];
    return true;
}

static bool lab_echo_queue_message(const otMessage *msg, uint16_t *seq)
{
    uint8_t header[48];
    return otMessageGetLength(msg) == 80 && otMessageRead(msg, 0, header, sizeof(header)) == sizeof(header) &&
           lab_echo_queue_header(header, seq);
}
/* OPENBR_ECHO_QUEUE_END */
]=])
    set(drain "static esp_err_t process_thread_transmit(otInstance *instance)")
    string(REPLACE "${drain}" "${helpers}\n${drain}" code "${code}")
    set(send "            otError ot_error = otIp6Send(esp_openthread_get_instance(), msg);")
    string(REPLACE "${send}" [=[            uint16_t seq = 0;
            bool observe = lab_echo_queue_message(msg, &seq);
            otError ot_error = otIp6Send(esp_openthread_get_instance(), msg);
            if (observe) {
                lab_echo_queue_record(seq, ot_error == OT_ERROR_NONE ? 'q' : ot_error == OT_ERROR_DROP ? 'd' : 'x');
            }]=] code "${code}")

    # Each failure goes to the SDK's common exit. In particular a failed
    # eventfd write leaves the message owned by the FIFO, unlike a full FIFO.
    set(admit "static esp_err_t openthread_netif_transmit(void *handle, void *buffer, size_t len)\n{")
    string(REPLACE "${admit}" "${admit}\n    uint16_t seq = 0;\n    bool observe = buffer && len == 80 && lab_echo_queue_header(buffer, &seq);\n    char stage = 'u';" code "${code}")
    set(allocate "    message = otIp6NewMessage(esp_openthread_get_instance(), &settings);")
    string(REPLACE "${allocate}" "    stage = 'a';\n${allocate}" code "${code}")
    set(append "    ot_error = otMessageAppend(message, buffer, len);")
    string(REPLACE "${append}" "    stage = 'p';\n${append}" code "${code}")
    set(enqueue "    if (xQueueSend(s_packet_queue, &message, 0) != pdTRUE) {")
    string(REPLACE "${enqueue}" "    stage = 'f';\n${enqueue}" code "${code}")
    string(REPLACE [=[    VerifyOrExit(notify_packets_pending() == ESP_OK, error = ESP_FAIL);

exit:]=] [=[    stage = 'w';
    VerifyOrExit(notify_packets_pending() == ESP_OK, error = ESP_FAIL);
    stage = 'e';

exit:
    if (observe) {
        lab_echo_queue_record(seq, stage);
    }]=] code "${code}")
    file(CONFIGURE OUTPUT "${output}" CONTENT "@code@" @ONLY)
endfunction()
