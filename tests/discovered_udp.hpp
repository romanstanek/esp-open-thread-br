#pragma once

// Validate the actual 1-byte UDP datagram even on negative controls.
// A malformed packet must never count as a policy rejection.
static void CheckUdp(const uint8_t *in, const Ip6::Address &src, const Ip6::Address &dst,
                     uint16_t sport, uint16_t dport)
{
    auto word = [in](unsigned index) { return (in[index] << 8) | in[index+1]; };
    VerifyOrQuit((in[0] >> 4) == 6 && word(4) == 9 && in[6] == 17 && word(44) == 9 &&
                 !memcmp(in + 8, src.mFields.m8, 16) && !memcmp(in + 24, dst.mFields.m8, 16) &&
                 word(40) == sport && word(42) == dport && word(46));
    unsigned sum = 9 + 17 + (in[48] << 8);
    for (unsigned index = 8; index < 48; index += 2) sum += word(index);
    VerifyOrQuit(sum % 65535 == 0);
}
