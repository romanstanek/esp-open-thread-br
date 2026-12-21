typedef void *TaskHandle_t;
static bool fail_task_create;
#define xTaskCreate(fn, name, size, arg, priority, out) \
    ((void)(fn), fail_task_create ? 0 : (*(out) = (void *)1, pdPASS))
