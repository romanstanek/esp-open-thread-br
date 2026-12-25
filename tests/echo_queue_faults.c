// Offline fault injection for the generated ESP netif transmit and drain paths.
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>

#ifdef NDEBUG
#error "Queue fault tests require assertions"
#endif

typedef int esp_err_t;
typedef int otInstance;
typedef enum { OT_ERROR_NONE, OT_ERROR_DROP, OT_ERROR_NO_BUFS } otError;
typedef struct { bool mLinkSecurityEnabled; unsigned mPriority; } otMessageSettings;
typedef struct { uint8_t data[81]; uint16_t len; } otMessage;
enum { ESP_OK, ESP_FAIL, ESP_ERR_INVALID_STATE, ESP_ERR_NO_MEM };
enum { OT_DEVICE_ROLE_DISABLED, OT_DEVICE_ROLE_ROUTER, OT_MESSAGE_PRIORITY_LOW, OT_MESSAGE_PRIORITY_NORMAL };
enum { pdTRUE = 1, CAPACITY = 2 };
#define portMAX_DELAY UINT32_MAX
#define ESP_LOGW(...) ((void)0)
#define ESP_LOGE(...) ((void)0)
#define ESP_LOGD(...) ((void)0)
#define ExitNow(...) do { __VA_ARGS__; goto exit; } while (0)
#define VerifyOrExit(cond, ...) do { if (!(cond)) ExitNow(__VA_ARGS__); } while (0)

static otInstance instance;
static struct { int event_fd; } s_openthread_netif_glue = {1};
static otMessage pool[CAPACITY + 1], *fifo[CAPACITY], **s_packet_queue;
static otMessage *pending, *dequeued;
static unsigned depth, wakes, allocations, frees, submissions;
static bool locked, fail_alloc, fail_append, fail_notify, short_read;
static otError send_result;
static char expected;
static uint16_t expected_seq;

void lab_echo_queue_record(uint16_t seq, char stage)
{
    assert(expected && seq == expected_seq && stage == expected);
    assert(locked == (strchr("uapfwe", stage) != NULL));
    if (!locked) assert(!dequeued); // otIp6Send has already consumed it
    expected = 0;
}

static void esp_openthread_task_switching_lock_acquire(uint32_t wait)
{
    assert(wait == portMAX_DELAY && !locked);
    locked = true;
}

static void esp_openthread_task_switching_lock_release(void)
{
    assert(locked && !pending);
    locked = false;
}

static otInstance *esp_openthread_get_instance(void) { return &instance; }
static int otThreadGetDeviceRole(otInstance *ot) { assert(ot == &instance); return OT_DEVICE_ROLE_ROUTER; }

static otMessage *otIp6NewMessage(otInstance *ot, const otMessageSettings *settings)
{
    assert(locked && !pending && ot == &instance && settings->mLinkSecurityEnabled &&
           settings->mPriority == OT_MESSAGE_PRIORITY_NORMAL);
    if (fail_alloc) return NULL;
    for (unsigned i = 0; i <= CAPACITY; ++i) {
        if (&pool[i] == fifo[0] || &pool[i] == fifo[1]) continue;
        ++allocations;
        return pending = &pool[i];
    }
    assert(false);
    return NULL;
}

static otError otMessageAppend(otMessage *msg, const void *data, uint16_t len)
{
    assert(locked && msg == pending && len <= sizeof(msg->data));
    if (fail_append) return OT_ERROR_NO_BUFS;
    msg->len = len;
    memcpy(msg->data, data, len);
    return OT_ERROR_NONE;
}

static void otMessageFree(otMessage *msg)
{
    assert(locked && pending && msg == pending && (fail_append || depth == CAPACITY));
    pending = NULL;
    ++frees;
}

static int xQueueSend(otMessage **queue, otMessage **msg, int wait)
{
    assert(locked && queue == fifo && !wait && pending && *msg == pending);
    if (depth == CAPACITY) return 0;
    fifo[depth++] = pending;
    pending = NULL;
    return pdTRUE;
}

static int xQueueReceive(otMessage **queue, otMessage **msg, int wait)
{
    assert(!locked && queue == fifo && !wait && !dequeued);
    if (!depth) return 0;
    *msg = dequeued = fifo[0];
    fifo[0] = fifo[1];
    fifo[--depth] = NULL;
    return pdTRUE;
}

static unsigned uxQueueMessagesWaiting(otMessage **queue) { assert(queue == fifo); return depth; }
static uint16_t otMessageGetLength(const otMessage *msg) { assert(dequeued && msg == dequeued); return msg->len; }

static uint16_t otMessageRead(const otMessage *msg, uint16_t offset, void *out, uint16_t len)
{
    assert(dequeued && msg == dequeued && offset + len <= msg->len);
    if (short_read) --len;
    memcpy(out, msg->data + offset, len);
    return len;
}

static otError otIp6Send(otInstance *ot, otMessage *msg)
{
    assert(ot == &instance && dequeued && msg == dequeued);
    memset(msg, 0xa5, sizeof(*msg)); // All results transfer ownership.
    dequeued = NULL;
    ++submissions;
    return send_result;
}

static ssize_t signal_write(int fd, const uint64_t *value, size_t len)
{
    assert(fd == 1 && *value == 1 && len == sizeof(*value));
    if (fail_notify) return -1;
    ++wakes;
    return sizeof(*value);
}

static ssize_t signal_read(int fd, uint64_t *value, size_t len)
{
    assert(fd == 1 && wakes && len == sizeof(*value));
    *value = wakes;
    wakes = 0;
    return sizeof(*value);
}

#define read signal_read
#define write signal_write
#include "esp_echo_glue.inc"
#undef write
#undef read

static void push(uint8_t *p, size_t len, char stage, esp_err_t result)
{
    expected = stage;
    if (stage) expected_seq = (p[46] << 8) | p[47];
    assert(openthread_netif_transmit(NULL, p, len) == result);
    assert(!expected && !locked && !pending && allocations == frees + submissions + depth);
}

static void drain(otError result, char stage, uint16_t seq)
{
    expected = stage;
    expected_seq = seq;
    send_result = result;
    unsigned before = submissions;
    assert(process_thread_transmit(&instance) == ESP_OK);
    assert(!expected && !dequeued && submissions == before + 1 && allocations == frees + submissions + depth);
}

int main(void)
{
    // Deliberately unaligned. The hook classifies headers, not payloads.
    _Alignas(4) uint8_t storage[82] = {0};
    uint8_t *p = storage + 1;
    p[0] = 0x60;
    p[5] = 40;
    p[6] = 58;
    p[7] = 64;
    p[8] = p[24] = 0xfd;
    p[23] = 1;
    p[39] = 2;
    p[40] = 129;
    p[46] = 0xab;
    p[47] = 0xcd;

    push(p, 80, 'u', ESP_ERR_INVALID_STATE);
    s_packet_queue = fifo;
    fail_alloc = true;
    push(p, 80, 'a', ESP_ERR_NO_MEM);
    fail_alloc = false;
    fail_append = true;
    push(p, 80, 'p', ESP_ERR_NO_MEM);
    fail_append = false;
    assert(!depth && !wakes && allocations == 1 && frees == 1);

    fail_notify = true;
    push(p, 80, 'w', ESP_FAIL);
    fail_notify = false;
    assert(depth == 1 && !wakes);
    p[46] = p[47] = 0;
    push(p, 80, 'e', ESP_OK);
    p[46] = p[47] = 0xff;
    push(p, 80, 'f', ESP_ERR_NO_MEM);
    assert(depth == 2 && wakes == 1 && frees == 2);
    // A failed submission stops this drain and signals the remaining entry.
    drain(OT_ERROR_DROP, 'd', 0xabcd);
    assert(depth == 1 && wakes == 1);
    drain(OT_ERROR_NONE, 'q', 0);
    push(p, 80, 'e', ESP_OK);
    drain(OT_ERROR_NO_BUFS, 'x', 0xffff);
    assert(!depth && !wakes && submissions == 3);

    // A failed re-notification belongs to the drain, not a fresh enqueue.
    push(p, 80, 'e', ESP_OK);
    p[47] = 1;
    push(p, 80, 'e', ESP_OK);
    fail_notify = true;
    expected = 'd';
    expected_seq = 0xffff;
    send_result = OT_ERROR_DROP;
    assert(process_thread_transmit(&instance) == ESP_FAIL);
    assert(!expected && !dequeued && depth == 1 && !wakes && submissions == 4);
    fail_notify = false;
    // Explicitly continue the fixture after the error. The next unrelated
    // packet wakes the retained reply without generating a queue record.
    p[40] = 128;
    push(p, 80, 0, ESP_OK);
    p[40] = 129;
    expected = 'q';
    expected_seq = 0xff01;
    send_result = OT_ERROR_NONE;
    assert(process_thread_transmit(&instance) == ESP_OK);
    assert(!expected && !dequeued && !depth && !wakes && submissions == 6);

    // Non-matches must still follow the same SDK path without telemetry.
    const uint8_t changes[][2] = {
        {0, 0x40}, {4, 1}, {5, 39}, {6, 17}, {6, 0}, {8, 0xff}, {24, 0xff}, {40, 128}, {41, 1}
    };
    for (unsigned i = 0; i < sizeof(changes) / sizeof(changes[0]); ++i) {
        unsigned offset = changes[i][0];
        uint8_t saved = p[offset];
        p[offset] = changes[i][1];
        push(p, 80, 0, ESP_OK);
        drain(OT_ERROR_NONE, 0, 0);
        p[offset] = saved;
    }
    for (unsigned offset = 8; offset <= 24; offset += 16) {
        uint8_t saved[16];
        memcpy(saved, p + offset, 16);
        memset(p + offset, 0, 16);
        push(p, 80, 0, ESP_OK);
        drain(OT_ERROR_NONE, 0, 0);
        memcpy(p + offset, saved, 16);
    }
    const uint8_t lengths[] = {0, 1, 40, 47, 48, 79, 81};
    for (unsigned i = 0; i < sizeof(lengths); ++i) {
        push(p, lengths[i], 0, ESP_OK);
        drain(OT_ERROR_NONE, 0, 0);
    }
    push(p, 80, 'e', ESP_OK);
    short_read = true;
    drain(OT_ERROR_NONE, 0, 0);
    assert(!depth && !wakes && allocations == frees + submissions);
    puts("PASS  ESP echo queue outcomes, ownership and unrelated traffic");
    return 0;
}
