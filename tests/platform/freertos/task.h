typedef void *TaskHandle_t;
#define xTaskCreate(fn, name, size, arg, priority, out) ((void)(fn), *(out) = (void *)1, pdPASS)
