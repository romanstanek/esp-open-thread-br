// Linked into the pinned simulation suites by srp_lifecycle.cmake. A failed
// VerifyOrQuit leaves without flushing stdout, which would drop the log
// lines just before the assertion, including the SRP client jitter draw.
#include <stdio.h>

namespace {
struct LineBufferedStdout
{
    LineBufferedStdout(void) { setvbuf(stdout, nullptr, _IOLBF, 0); }
} sLineBufferedStdout;
} // namespace
