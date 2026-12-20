typedef void *QueueHandle_t;
#define xQueueCreate(n, size) ((void *)1)
#define xQueueReceive(q, item, ticks) ((void)(ticks), 0)
#define xQueueSend(q, item, ticks) (1)
#define xQueueSendToFront(q, item, ticks) ((void)(item))
