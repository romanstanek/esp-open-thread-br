# Record the result of local echo handling without changing OT's error
# propagation. Both disabled replies and allocation failures return success.
function(openbr_echo_reply source output)
    file(SHA256 "${source}" digest)
    if(NOT digest STREQUAL "f90c0510fe187df6db236d2469f0e455c8655611bbed1bd5aef2580fd8bbd401")
        message(FATAL_ERROR "Review changed ICMP handler before recording echo outcomes")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${source}")
    file(READ "${source}" code)
    string(REPLACE [=[#include "icmp6.hpp"]=] [=[#include "net/icmp6.hpp"]=] code "${code}")
    string(REPLACE "namespace ot {" [=[extern "C" void lab_echo_outcome(otInstance *, uint16_t, char);

namespace ot {]=] code "${code}")
    # HandleMessage checked the checksum and type. The offset here still
    # points at the ICMP header, unlike the later registered callbacks.
    string(REPLACE "    OT_UNUSED_VARIABLE(aRequestHeader);" [=[    const bool observe = aRequestHeader.GetCode() == 0 && !aMessageInfo.GetSockAddr().IsMulticast() &&
                         !aMessageInfo.GetSockAddr().IsUnspecified() &&
                         aRequestMessage.GetLength() - aRequestMessage.GetOffset() == sizeof(Header) + 32;
    char outcome = 's';]=] code "${code}")
    string(REPLACE "    if (Get<Ip6>().NewMessage(replyMessage) != kErrorNone)" [=[    outcome = 'a';
    if (Get<Ip6>().NewMessage(replyMessage) != kErrorNone)]=] code "${code}")
    string(REPLACE "    replyMessage->SetLoopbackToHostAllowed(true);" [=[    outcome = 'p';
    replyMessage->SetLoopbackToHostAllowed(true);]=] code "${code}")
    set(send "    SuccessOrExit(error = Get<Ip6>().SendDatagram(replyMessage.PassOwnership(), replyMessageInfo, kProtoIcmp6));")
    string(REPLACE "${send}" "    outcome = 'f';\n${send}\n    outcome = 'q';" code "${code}")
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
    file(CONFIGURE OUTPUT "${output}" CONTENT "@code@" @ONLY)
endfunction()
