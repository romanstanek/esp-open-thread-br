// Unchanged TTLs refresh the mDNS cache silently. Observe the first
// publisher's responses on the lossless Nexus LAN before the power cut.
#pragma once
#include "net/dns_types.hpp"

struct RefreshTrace {
    Node &sender, &observer;
    const char *instance = "bench._demo._udp.local.";
    const char *hostname = "lab-node.local.";
    bool suppress = false;
    unsigned goodbyes = 0;
    bool dropGoodbyes = false;
    struct Record {
        const char *name;
        unsigned ttl = 0, last = 0, missing = 0, positives = 0;
    } records[4]{{"ptr"}, {"srv"}, {"txt"}, {"aaaa"}};

    static void Observe(const InfraIfPacketInfo &info, std::vector<uint8_t> &packet, PacketAction &action, void *context)
    {
        auto &trace = *static_cast<RefreshTrace *>(context);
        constexpr unsigned offset = sizeof(Ip6::Header) + sizeof(Ip6::UdpHeader);
        if (info.mSrcNodeId != trace.sender.GetId() || packet.size() < offset + sizeof(Dns::Header) ||
            packet[6] != Ip6::kProtoUdp || BigEndian::ReadUint16(&packet[40]) != 5353 ||
            BigEndian::ReadUint16(&packet[42]) != 5353 || !(packet[offset + 2] & 0x80)) return;
        Ip6::Address dest;
        memcpy(dest.mFields.m8, &packet[24], 16);
        if (!trace.observer.mInfraIf.HasAddress(dest) && !dest.IsMulticast()) return;

        if (trace.suppress) action.mDrop = true;

        // Use the SDK's DNS compression parser with offsets relative to
        // the DNS header. Do not count known answers in refresh queries.
        Message *message = trace.sender.Get<MessagePool>().Allocate(Message::kTypeIp6);
        VerifyOrQuit(message);
        SuccessOrQuit(message->AppendBytes(packet.data() + offset, packet.size() - offset));
        Dns::Header header;
        SuccessOrQuit(message->Read(0, header));
        uint16_t pos = sizeof(header);
        for (unsigned i = 0; i < header.GetQuestionCount(); ++i) {
            SuccessOrQuit(Dns::Name::ParseName(*message, pos));
            VerifyOrQuit(pos + sizeof(Dns::Question) <= message->GetLength());
            pos += sizeof(Dns::Question);
        }
        using RR = Dns::ResourceRecord;
        bool goodbye = false, positive = false;
        const unsigned answers = header.GetAnswerCount();
        const unsigned additional = answers + header.GetAuthorityRecordCount();
        for (unsigned i = 0; i < additional + header.GetAdditionalRecordCount(); ++i) {
            Dns::Name::Buffer owner;
            SuccessOrQuit(Dns::Name::ReadName(*message, pos, owner));
            RR rr;
            SuccessOrQuit(message->Read(pos, rr));
            VerifyOrQuit(pos + rr.GetSize() <= message->GetLength());
            uint16_t data = pos + sizeof(rr);
            pos += rr.GetSize();
            if (i >= answers && i < additional) continue;
            const char *instance = trace.instance;
            unsigned index;
            if (rr.GetType() == RR::kTypePtr && !strcmp(owner, "_demo._udp.local.")) {
                Dns::Name::Buffer target;
                SuccessOrQuit(Dns::Name::ReadName(*message, data, target));
                VerifyOrQuit(data == pos && !strcmp(target, instance));
                index = 0;
            } else if (rr.GetType() == RR::kTypeSrv && !strcmp(owner, instance)) {
                index = 1;
            } else if (rr.GetType() == RR::kTypeTxt && !strcmp(owner, instance)) {
                index = 2;
            } else if (rr.GetType() == RR::kTypeAaaa && !strcmp(owner, trace.hostname)) {
                index = 3;
            } else continue;
            VerifyOrQuit((rr.GetClass() & 0x7fff) == RR::kClassInternet);
            if (trace.suppress) {
                if (!rr.GetTtl()) trace.goodbyes |= 1u << index;
                continue;
            }
            if (trace.dropGoodbyes && !rr.GetTtl()) {
                trace.goodbyes |= 1u << index;
                goodbye = true;
                continue;
            }
            positive = true;
            VerifyOrQuit(rr.GetTtl());
            ++trace.records[index].positives;
            trace.records[index].ttl = rr.GetTtl();
            trace.records[index].last = Core::Get().GetNow().GetValue();
        }
        if (goodbye) {
            // Never count a positive refresh from a discarded datagram.
            VerifyOrQuit(!positive);
            action.mDrop = true;
        }
        message->Free();
    }

    void Sample(unsigned ms, bool ptr, bool srv, bool txt, bool aaaa)
    {
        const bool present[] = {ptr, srv, txt, aaaa};
        for (unsigned i = 0; i < 4; ++i)
            if (!present[i] && !records[i].missing) records[i].missing = ms;
    }

    void Check(unsigned cut)
    {
        for (const auto &r : records) {
            VerifyOrQuit(r.last && r.last <= cut && r.ttl && r.missing);
            unsigned age = cut - r.last;
            printf("refresh record=%s ttl_s=%u last_ms=-%u missing_ms=%u\n", r.name, r.ttl, age, r.missing);
            // A missing observation is rounded up to the next 100 ms sample.
            VerifyOrQuit(age + r.missing >= r.ttl * 1000 && age + r.missing <= r.ttl * 1000 + 100);
        }
    }
};
