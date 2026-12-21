#pragma once
// One bounded FIFO, with the same nonblocking front insertion used for link loss.
typedef struct test_queue {
    size_t size, count;
    unsigned char data[8][64];
} *QueueHandle_t;

static bool fail_queue_create;
static QueueHandle_t xQueueCreate(unsigned capacity, size_t size)
{
    static struct test_queue queue;
    assert(capacity == 8 && size <= sizeof(queue.data[0]));
    if (fail_queue_create) return NULL;
    queue.size = size;
    return &queue;
}

static int xQueueSend(QueueHandle_t q, const void *item, unsigned ticks)
{
    if (q->count == 8) return 0;
    memcpy(q->data[q->count++], item, q->size);
    return pdTRUE;
}

static int xQueueSendToFront(QueueHandle_t q, const void *item, unsigned ticks)
{
    if (q->count == 8) return 0;
    memmove(q->data + 1, q->data, q->count * sizeof(q->data[0]));
    memcpy(q->data[0], item, q->size);
    q->count++;
    return pdTRUE;
}

static int xQueueReceive(QueueHandle_t q, void *item, unsigned ticks)
{
    if (!q->count) return 0;
    memcpy(item, q->data[0], q->size);
    memmove(q->data, q->data + 1, --q->count * sizeof(q->data[0]));
    return pdTRUE;
}
