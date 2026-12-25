"""Add per-datagram probes to a test copy of the pinned OpenThread forwarder."""
from hashlib import sha256
from pathlib import Path
import sys

DIGEST = "379206509064f5959a64c163c245c57a95ceb52627865391490e211a69d4ba6f"


def fragment_changes():
    changes = []
    for marker, callback in (
        ("mMeshSource, mMeshDest, addFragHeader);",
         "fragmentTrace.Prepare(&GetInstance(), mSendMessage, mSendMessage->GetOffset(), mSendMessage->GetDatagramTag());"),
        ("Error txError = aFrameTxError;", "fragmentTrace.Done(&GetInstance(), aFrameTxError);"),
        ("LogMessage(kMessageReassemblyDrop, message, kErrorReassemblyTimeout);",
         "fragmentTrace.Timeout(&GetInstance(), &message, message.GetDatagramTag(), message.GetOffset(), now.GetValue());"),
    ):
        changes.append((marker, marker + "\n        " + callback))
    # After the receiver matched the fragment to an existing reassembly,
    # before it appends the payload. The simulated MAC still acknowledges.
    write = "message->WriteData(message->GetOffset(), aRxInfo.mFrameData);"
    changes.append((write, "VerifyOrExit(!fragmentTrace.Skip(&GetInstance(), message->GetDatagramTag(), "
                     "message->GetOffset()), error = kErrorDrop);\n        " + write))
    return changes


if __name__ == "__main__":
    source, output = map(Path, sys.argv[1:])
    data = source.read_bytes()
    if sha256(data).hexdigest() != DIGEST:
        raise ValueError("unexpected OpenThread mesh forwarder")
    include = '#include "instance/instance.hpp"'
    code = data.decode()
    for old, new in [(include, include + '\n#include "nexus_fragment.hpp"'), *fragment_changes()]:
        if code.count(old) != 1:
            raise ValueError("unexpected forwarder layout")
        code = code.replace(old, new)
    output.write_text(code)
