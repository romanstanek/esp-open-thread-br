# Record the result of local echo handling without changing OT's error
# propagation. Both disabled replies and allocation failures return success.
function(openbr_echo_reply source output)
    file(SHA256 "${source}" digest)
    if(NOT digest STREQUAL "f90c0510fe187df6db236d2469f0e455c8655611bbed1bd5aef2580fd8bbd401")
        message(FATAL_ERROR "Review changed ICMP handler before recording echo outcomes")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    file(READ "${source}" code)
    set(prev "${code}")
    string(REPLACE [=[#include "icmp6.hpp"]=] [=[#include "net/icmp6.hpp"]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected icmp6.hpp include in ${source}")
    endif()
    set(prev "${code}")
    string(REPLACE "namespace ot {" [=[extern "C" void lab_echo_outcome(otInstance *, uint16_t, char);

namespace ot {]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected namespace ot in ${source}")
    endif()
    # HandleMessage checked the checksum and type. The offset here still
    # points at the ICMP header, unlike the later registered callbacks.
    set(prev "${code}")
    string(REPLACE "    OT_UNUSED_VARIABLE(aRequestHeader);" [=[    const bool observe = aRequestHeader.GetCode() == 0 && !aMessageInfo.GetSockAddr().IsMulticast() &&
                         !aMessageInfo.GetSockAddr().IsUnspecified() &&
                         aRequestMessage.GetLength() - aRequestMessage.GetOffset() == sizeof(Header) + 32;
    char outcome = 's';]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected OT_UNUSED_VARIABLE(aRequestHeader) in ${source}")
    endif()
    set(prev "${code}")
    string(REPLACE "    if (Get<Ip6>().NewMessage(replyMessage) != kErrorNone)" [=[    outcome = 'a';
    if (Get<Ip6>().NewMessage(replyMessage) != kErrorNone)]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected replyMessage allocation in ${source}")
    endif()
    set(prev "${code}")
    string(REPLACE "    replyMessage->SetLoopbackToHostAllowed(true);" [=[    outcome = 'p';
    replyMessage->SetLoopbackToHostAllowed(true);]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected SetLoopbackToHostAllowed in ${source}")
    endif()
    set(send "    SuccessOrExit(error = Get<Ip6>().SendDatagram(replyMessage.PassOwnership(), replyMessageInfo, kProtoIcmp6));")
    set(prev "${code}")
    string(REPLACE "${send}" "    outcome = 'f';\n${send}\n    outcome = 'q';" code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected SendDatagram call in ${source}")
    endif()
    set(prev "${code}")
    string(REPLACE [=[exit:
    return error;
}

} // namespace Ip6]=] [=[exit:
    if (observe)
    {
        lab_echo_outcome(&GetInstance(), aRequestHeader.GetSequence(), outcome);
    }
    return error;
}

} // namespace Ip6]=] code "${code}")
    if(code STREQUAL prev)
        message(FATAL_ERROR "Expected HandleEchoRequest exit block in ${source}")
    endif()
    file(CONFIGURE OUTPUT "${output}" CONTENT "@code@" @ONLY)
endfunction()
