#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <arpa/inet.h>
#include "policy.h"
#include "eligibility.h"

static void address(uint8_t *out, const char *ip)
{
    assert(inet_pton(AF_INET6, ip, out) == 1);
}

int main(void)
{
    assert(lab_role_allowed(OT_DEVICE_ROLE_LEADER, false));
    assert(lab_role_allowed(OT_DEVICE_ROLE_LEADER, true));
    assert(!lab_role_allowed(OT_DEVICE_ROLE_ROUTER, false));
    assert(lab_role_allowed(OT_DEVICE_ROLE_ROUTER, true));
    for (int mode = 0; mode <= 1; mode++) {
        assert(!lab_role_allowed(OT_DEVICE_ROLE_DISABLED, mode));
        assert(!lab_role_allowed(OT_DEVICE_ROLE_DETACHED, mode));
        assert(!lab_role_allowed(OT_DEVICE_ROLE_CHILD, mode));
    }
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_DETACHED, true) == LAB_PAUSE);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_CHILD, true) == LAB_PAUSE);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_ROUTER, true) == LAB_RESUME);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_LEADER, true) == LAB_RESUME);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_DISABLED, true) == LAB_CANCEL);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_ROUTER, false) == LAB_CANCEL);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE, OT_DEVICE_ROLE_LEADER, false) == LAB_KEEP);
    assert(lab_transition(OT_CHANGED_THREAD_ROLE | OT_CHANGED_ACTIVE_DATASET,
                          OT_DEVICE_ROLE_LEADER, true) == LAB_CANCEL);
    otOperationalDatasetTlvs original = { .mLength = 3, .mTlvs = {1, 1, 10} };
    otOperationalDatasetTlvs restored = original;
    assert(lab_same_dataset(&original, &restored));
    restored.mTlvs[2]++;
    assert(!lab_same_dataset(&original, &restored));
    restored.mLength = 2;
    assert(!lab_same_dataset(&original, &restored));
    const uint8_t a[] = {1,2,3,4,5,6,7,8}, b[] = {1,2,3,4,5,6,7,9};
    const uint8_t prefix[] = {0xfd,1,2,3,4,5,7,8};
    assert(lab_local_prefix_matches(prefix, a));
    assert(!lab_local_prefix_matches(prefix, b));
    assert(!lab_local_prefix_matches((uint8_t[]){0xfc,1,2,3,4,5,7,8}, a));
    struct lab_partition partition = {0};
    assert(!lab_partition_ready(&partition, 1, false, 0));
    assert(!lab_partition_ready(&partition, 1, true, 5000));
    assert(!lab_partition_ready(&partition, 1, true, 7999));
    assert(lab_partition_ready(&partition, 1, true, 8000));
    assert(!lab_partition_ready(&partition, 2, true, 9000));
    assert(!lab_partition_ready(&partition, 2, false, 12000));
    assert(!lab_partition_ready(&partition, 2, true, 15000));
    assert(lab_partition_ready(&partition, 2, true, 18000));
    assert(!lab_takeover(&partition, 3, 18001));
    partition.qualified_router = true;
    assert(!lab_takeover(&partition, 2, 18001));
    assert(lab_takeover(&partition, 3, 18001));
    struct lab_partition isolated = partition;
    assert(!lab_takeover(&isolated, 4, 18100));
    assert(lab_partition_ready(&isolated, 3, false, 23000));
    assert(!lab_partition_ready(&isolated, 3, false, 23001));
    assert(!lab_partition_ready(&isolated, 3, true, 23002));
    assert(lab_partition_ready(&partition, 3, false, 18002));
    assert(lab_partition_ready(&partition, 3, true, 19000));
    assert(!lab_partition_ready(&partition, 3, false, 19001));
    puts("PASS  bounded leader promotion, neighbor recovery and isolation timeout");
    otCacheEntryInfo entry = {.mState = OT_CACHE_ENTRY_STATE_RETRY_QUERY, .mTimeout = 15};
    memcpy(entry.mTarget.mFields.m8, prefix, 8);
    assert(lab_election_retry(&entry, prefix));
    entry.mTimeout = 0;
    assert(!lab_election_retry(&entry, prefix));
    entry.mTimeout = 15;
    entry.mRampDown = true;
    assert(!lab_election_retry(&entry, prefix));
    entry.mRampDown = false;
    assert(!lab_election_retry(&entry, b));
    for (int i = 0; i < OT_CACHE_ENTRY_STATE_RETRY_QUERY; i++) {
        entry.mState = i;
        assert(!lab_election_retry(&entry, prefix));
    }
    puts("PASS  election retry excludes active, expired, ramp-down and unrelated entries");
    unsigned withdrawal = lab_link_epoch(), snapshot = lab_generation();
    lab_invalidate();
    assert(snapshot != lab_generation() && withdrawal == lab_link_epoch());
    lab_link_down();
    assert(withdrawal != lab_link_epoch());
    puts("PASS  isolated leader, partition changes, withdrawal and disconnect epochs");
    puts("PASS  automatic and manual role gates, stale local prefix rejection");
    uint8_t p[48] = { 0x60, 0, 0, 0, 0, 8, 58, 64, [40] = 128 };
    address(p + 8, "fd5a:33b4:1701:1::2");
    address(p + 24, "fd5a:33b4:1701:2:1234:5678:ab00:cdef");
    assert(lab_route(p + 8) == ETHERNET);
    assert(lab_route(p + 24) == THREAD);
    assert(echo_route(ETHERNET, p, 48) == THREAD);
    assert(echo_route(ETHERNET, p, 60) == THREAD); // padding
    assert(echo_route(THREAD, p, 48) == OTHER);
    assert(echo_route(OTHER, p, 48) == OTHER);
    assert(echo_route(ETHERNET, p, 47) == OTHER);
    for (unsigned i = 0; i < 48; i++) {
        if ((i >= 8 && i < 32) || i == 0 || i == 4 || i == 5 ||
            i == 6 || i == 7 || i == 40 || i == 41) {
            uint8_t copy[48];
            memcpy(copy, p, 48);
            copy[i] = i == 7 ? 1 : copy[i] ^ 0xff;
            assert(echo_route(ETHERNET, copy, 48) == OTHER);
        }
    }
    p[4] = 4; p[5] = 216; // 1240 byte payload
    assert(echo_route(ETHERNET, p, 1280) == THREAD);
    assert(echo_route(ETHERNET, p, 1279) == OTHER);
    p[5]++;
    assert(echo_route(ETHERNET, p, 1281) == OTHER);
    p[4] = 0; p[5] = 8;
    address(p + 8, "fd5a:33b4:1701:2:1234:5678:ab00:cdef");
    address(p + 24, "fd5a:33b4:1701:1::2");
    assert(echo_route(THREAD, p, 48) == OTHER);
    p[40] = 129;
    assert(echo_route(THREAD, p, 48) == ETHERNET);
    assert(echo_route(ETHERNET, p, 48) == OTHER);
    p[39] = 3;
    assert(echo_route(THREAD, p, 48) == OTHER);
    address(p + 24, "ff02::1");
    assert(lab_route(p + 24) == OTHER);
    assert(echo_route(THREAD, p, 48) == OTHER);
    address(p + 8, "fd00:42::1234");
    address(p + 24, "fd00:55::abcd");
    lab_begin_auto();
    lab_auto_routes(lab_generation(), p + 24, p + 8);
    assert(echo_route(THREAD, p, 48) == ETHERNET);
    assert(lab_route(ethernet_router) == OTHER);
    lab_auto_routes(lab_generation(), p + 8, p + 8);
    assert(echo_route(THREAD, p, 48) == OTHER);
    lab_auto_routes(lab_generation(), NULL, NULL);
    assert(lab_route(p + 24) == OTHER);
    puts("PASS  automatic prefix replacement, overlap and withdrawal");
    puts("PASS  lab prefixes, echo directions, malformed and out-of-scope traffic");
}
