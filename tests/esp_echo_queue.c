// Run the pinned ESP netif transmit functions against Nexus OpenThread.
// Only the task lock, FreeRTOS queue and eventfd are single-threaded shims.
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <sys/types.h>

#include <openthread/ip6.h>
#include <openthread/message.h>
#include <openthread/thread.h>
#include "esp_echo_queue.h"

#ifdef NDEBUG
#error "ESP queue ownership checks require assertions"
#endif

typedef int esp_err_t;
enum { ESP_OK, ESP_FAIL, ESP_ERR_INVALID_STATE, ESP_ERR_NO_MEM };
enum { pdTRUE = 1, QUEUE_SIZE = 10, ECHO_SIZE = 80, FULL_ECHO_SIZE = 1280 };
#define portMAX_DELAY UINT32_MAX
#define ESP_LOGW(...) ((void)0)
#define ESP_LOGE(...) ((void)0)
#define ESP_LOGD(...) ((void)0)
#define ExitNow(...) do { __VA_ARGS__; goto exit; } while (0)
#define VerifyOrExit(cond, ...) do { if (!(cond)) ExitNow(__VA_ARGS__); } while (0)

static otInstance *owner;
static struct { int event_fd; } s_openthread_netif_glue = {1};
static otMessage *fifo[QUEUE_SIZE];
static otMessage **s_packet_queue;
static unsigned depth, wakes;
static bool locked, fail_write;
// Exactly one owner at a time: transmit function, FIFO, drain, then OT.
static otMessage *pending, *dequeued;

static otInstance *esp_openthread_get_instance(void) { return owner; }

static void esp_openthread_task_switching_lock_acquire(uint32_t delay)
{
    assert(delay == portMAX_DELAY && !locked);
    locked = true;
}

static void esp_openthread_task_switching_lock_release(void)
{
    assert(locked && !pending);
    locked = false;
}

static otMessage *allocate(otInstance *instance, const otMessageSettings *settings)
{
    assert(locked && !pending && instance == owner);
    assert(settings->mLinkSecurityEnabled && settings->mPriority == OT_MESSAGE_PRIORITY_NORMAL);
    pending = otIp6NewMessage(instance, settings);
    assert(pending);
    return pending;
}

static void discard(otMessage *message)
{
    // Only a full queue may free this fixture's unqueued message.
    assert(locked && message == pending && depth == QUEUE_SIZE);
    pending = NULL;
    otMessageFree(message);
}

static int xQueueSend(otMessage **queue, otMessage **message, int wait)
{
    assert(queue == fifo && !wait && locked && pending && *message == pending);
    if (depth == QUEUE_SIZE) return 0;
    fifo[depth++] = pending;
    pending = NULL;
    return pdTRUE;
}

static int xQueueReceive(otMessage **queue, otMessage **message, int wait)
{
    assert(queue == fifo && !wait && !locked && !dequeued);
    if (!depth) return 0;
    *message = dequeued = fifo[0];
    memmove(fifo, fifo + 1, --depth * sizeof(*fifo));
    fifo[depth] = NULL;
    return pdTRUE;
}

static unsigned uxQueueMessagesWaiting(otMessage **queue)
{
    assert(queue == fifo);
    return depth;
}

static otError submit(otInstance *instance, otMessage *message)
{
    assert(instance == owner && message && message == dequeued);
    dequeued = NULL;
    // otIp6Send takes ownership on every return path.
    otError error = otIp6Send(instance, message);
    assert(error == OT_ERROR_NONE);
    return error;
}

static ssize_t signal_write(int fd, const uint64_t *value, size_t len)
{
    assert(fd == s_openthread_netif_glue.event_fd && len == sizeof(*value) && *value == 1);
    if (fail_write) return -1;
    ++wakes;
    return sizeof(*value);
}

static ssize_t signal_read(int fd, uint64_t *value, size_t len)
{
    assert(fd == s_openthread_netif_glue.event_fd && len == sizeof(*value) && wakes);
    *value = wakes;
    wakes = 0;
    return sizeof(*value);
}

#define write signal_write
#define read signal_read
#define otIp6NewMessage allocate
#define otMessageFree discard
#define otIp6Send submit
#include "esp_echo_glue.inc"
#undef otIp6Send
#undef otMessageFree
#undef otIp6NewMessage
#undef read
#undef write

void echo_queue_start(otInstance *instance)
{
    assert(instance && !depth && !wakes && !locked && !pending && !dequeued);
    owner = instance;
    s_packet_queue = fifo;
}

unsigned echo_queue_depth(void) { return depth; }
unsigned echo_queue_wakes(void) { return wakes; }

int echo_queue_push(const uint8_t *packet, bool fail_notify)
{
    return echo_queue_push_sized(packet, fail_notify, ECHO_SIZE);
}

int echo_queue_push_sized(const uint8_t *packet, bool fail_notify, unsigned size)
{
    assert(owner && packet && (size == ECHO_SIZE || size == FULL_ECHO_SIZE));
    assert(packet[0] >> 4 == 6 && 40u + packet[4] * 256u + packet[5] == size);
    assert(packet[6] == 58 && packet[40] == 129);
    unsigned before = depth, signals = wakes;
    fail_write = fail_notify;
    esp_err_t result = openthread_netif_transmit(NULL, (void *)packet, size);
    fail_write = false;
    assert(!locked && !pending);
    if (before == QUEUE_SIZE) {
        assert(result == ESP_ERR_NO_MEM && depth == before && wakes == signals);
        return 1;
    }
    // Even if the wake failed, the queue retains the actual copied reply.
    uint8_t copy[FULL_ECHO_SIZE];
    assert(depth == before + 1 && wakes == signals + !fail_notify);
    assert(otMessageGetLength(fifo[before]) == size);
    assert(otMessageRead(fifo[before], 0, copy, (uint16_t)size) == size);
    assert(!memcmp(packet, copy, size));
    assert(result == (fail_notify ? ESP_FAIL : ESP_OK));
    return fail_notify ? 2 : 0;
}

void echo_queue_force_wake(void)
{
    // Artificial recovery control for a stalled, unwoken FIFO. No new packet.
    assert(owner && depth && !wakes && !locked && !fail_write);
    esp_err_t result = notify_packets_pending();
    assert(result == ESP_OK && wakes == 1);
}

void echo_queue_drain(void)
{
    // The real main loop only calls process_thread_transmit on a readable fd.
    if (!wakes) return;
    esp_err_t result = process_thread_transmit(owner);
    assert(result == ESP_OK && !depth && !wakes && !dequeued);
}
