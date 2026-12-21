typedef void *TaskHandle_t;
extern bool fail_task_create;
#define xTaskCreate(fn, name, size, arg, priority, out) \
    ((void)(fn), fail_task_create ? 0 : (*(out) = (void *)1, pdPASS))
void vTaskDelay(unsigned ticks);
void vTaskDelete(TaskHandle_t task);
