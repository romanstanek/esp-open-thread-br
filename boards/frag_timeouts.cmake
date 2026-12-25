# Observe the filled portion only. A partial datagram has no verified
# ICMP checksum and cannot establish the identity of a sender.
function(openbr_frag_timeouts source output)
    file(SHA256 "${source}" digest)
    if(NOT digest STREQUAL "379206509064f5959a64c163c245c57a95ceb52627865391490e211a69d4ba6f")
        message(FATAL_ERROR "Review changed OpenThread reassembly timeout handling")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    file(READ "${source}" code)
    set(prev "${code}")
    string(REPLACE [=[#include "mesh_forwarder.hpp"]=] [=[#include "thread/mesh_forwarder.hpp"]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected mesh_forwarder.hpp include in ${source}")
    endif()
    set(prev "${code}")
    string(REPLACE "namespace ot {" [=[extern "C" void lab_frag_timeout_record(const uint8_t *, uint16_t, uint16_t);

namespace ot {]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected namespace ot in ${source}")
    endif()
    set(marker "            LogMessage(kMessageReassemblyDrop, message, kErrorReassemblyTimeout);")
    set(prev "${code}")
    string(REPLACE "${marker}" [=[            LogMessage(kMessageReassemblyDrop, message, kErrorReassemblyTimeout);
            if (message.GetType() == Message::kTypeIp6 && message.GetLength() == 1280 &&
                message.GetOffset() >= 48 && message.GetOffset() < message.GetLength())
            {
                uint8_t header[48];
                if (otMessageRead(&message, 0, header, sizeof(header)) == sizeof(header))
                {
                    // The 16-bit Lowpan::FragmentHeader tag is stored in a 32-bit Message field.
                    lab_frag_timeout_record(header, static_cast<uint16_t>(message.GetDatagramTag()), message.GetOffset());
                }
            }]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected reassembly drop marker in ${source}")
    endif()
    file(CONFIGURE OUTPUT "${output}" CONTENT "@code@" @ONLY)
endfunction()
