// Host partition API for the pinned app_update code. Only otadata is writable.
#pragma once

#ifndef CONFIG_BOOTLOADER_APP_ROLLBACK
#define CONFIG_BOOTLOADER_APP_ROLLBACK 1
#endif
#define OTA_SLOT(i) ((i) & 0x0F)

enum {
    ESP_ERR_NOT_SUPPORTED = 0x106,
    ESP_ERR_OTA_VALIDATE_FAILED = 0x1503,
    ESP_PARTITION_TYPE_APP = 0,
    ESP_PARTITION_TYPE_DATA = 1,
    ESP_PARTITION_SUBTYPE_DATA_OTA = 0,
    ESP_PARTITION_SUBTYPE_APP_FACTORY = 0,
    ESP_PARTITION_SUBTYPE_APP_TEST = 0x20,
    ESP_PARTITION_SUBTYPE_APP_OTA_MIN = 0x10,
    ESP_PARTITION_SUBTYPE_APP_OTA_0 = 0x10,
    ESP_PARTITION_SUBTYPE_APP_OTA_1 = 0x11,
    ESP_PARTITION_SUBTYPE_APP_OTA_MAX = 0x20,
    ESP_PARTITION_MMAP_DATA = 0,
    ESP_PARTITION_MMAP_BLOCKS_WRITE = 1 << 1,
};

typedef unsigned esp_partition_subtype_t;
typedef unsigned esp_partition_mmap_handle_t;
typedef struct {
    char label[17];
    unsigned type;
    esp_partition_subtype_t subtype;
    uint32_t address, size, erase_size;
} esp_partition_t;

static const esp_partition_t ota_slots[2] = {
    {"ota_0", ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_APP_OTA_0, 0x20000, 0x200000, SPI_SEC_SIZE},
    {"ota_1", ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_APP_OTA_1, 0x220000, 0x200000, SPI_SEC_SIZE},
};
static const esp_partition_t ota_metadata = {
    "otadata", ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_OTA, 0xf000, 0x2000, SPI_SEC_SIZE,
};
_Static_assert(sizeof(metadata) == 2 * SPI_SEC_SIZE, "otadata needs two sectors");

static const esp_partition_t *esp_ota_get_running_partition(void)
{
    assert(running < 2);
    return &ota_slots[running];
}

static const esp_partition_t *esp_partition_verify(const esp_partition_t *part)
{
    return part == &ota_slots[0] || part == &ota_slots[1] ? part : NULL;
}

static const esp_partition_t *esp_partition_find_first(unsigned type, esp_partition_subtype_t subtype,
                                                       const char *label)
{
    assert(!label);
    if (type == ESP_PARTITION_TYPE_DATA && subtype == ESP_PARTITION_SUBTYPE_DATA_OTA)
        return &ota_metadata;
    if (type == ESP_PARTITION_TYPE_APP && subtype >= ESP_PARTITION_SUBTYPE_APP_OTA_0 &&
        subtype <= ESP_PARTITION_SUBTYPE_APP_OTA_1)
        return &ota_slots[subtype - ESP_PARTITION_SUBTYPE_APP_OTA_0];
    return NULL; // No factory app in partitions-ota.csv.
}

static bool ota_mapped, ota_fail_erase, ota_fail_write, ota_drop_write, ota_error_after_write;

static esp_err_t esp_partition_mmap(const esp_partition_t *part, size_t offset, size_t size,
                                    unsigned flags, const void **out, esp_partition_mmap_handle_t *map)
{
    assert(part == &ota_metadata && offset == 0 && size == sizeof(metadata));
    assert(!ota_mapped && flags == (ESP_PARTITION_MMAP_DATA | ESP_PARTITION_MMAP_BLOCKS_WRITE));
    ota_mapped = true;
    *out = metadata;
    *map = 1;
    return ESP_OK;
}

static void esp_partition_munmap(esp_partition_mmap_handle_t map)
{
    assert(ota_mapped && map == 1);
    ota_mapped = false;
}

static esp_err_t esp_partition_erase_range(const esp_partition_t *part, size_t offset, size_t size)
{
    assert(!ota_mapped && part == &ota_metadata);
    assert((offset == 0 || offset == SPI_SEC_SIZE) && size == SPI_SEC_SIZE);
    if (ota_fail_erase) {
        ota_fail_erase = false;
        return ESP_FAIL;
    }
    memset(metadata + offset, 0xff, size);
    return ESP_OK;
}

static esp_err_t esp_partition_write(const esp_partition_t *part, size_t offset, const void *data, size_t size)
{
    assert(!ota_mapped && part == &ota_metadata);
    assert((offset == 0 || offset == SPI_SEC_SIZE) && size == sizeof(esp_ota_select_entry_t));
    for (size_t i = 0; i < size; ++i) assert(metadata[offset + i] == 0xff);
    if (ota_fail_write) {
        ota_fail_write = false;
        return ESP_FAIL;
    }
    if (ota_drop_write) {
        ota_drop_write = false;
        return ESP_OK;
    }
    memcpy(metadata + offset, data, size);
    if (ota_error_after_write) {
        ota_error_after_write = false;
        return ESP_FAIL;
    }
    return ESP_OK;
}

typedef enum { ESP_IMAGE_VERIFY_SILENT } esp_image_load_mode_t;
typedef struct { unsigned unused; } esp_image_metadata_t;

static esp_err_t esp_image_verify(esp_image_load_mode_t mode, const esp_partition_pos_t *pos,
                                  esp_image_metadata_t *data)
{
    assert(mode == ESP_IMAGE_VERIFY_SILENT && data);
    for (unsigned i = 0; i < 2; ++i) {
        if (pos->offset == ota_slots[i].address && pos->size == ota_slots[i].size)
            return bootable[i] ? ESP_OK : ESP_FAIL;
    }
    return ESP_FAIL;
}

#include "ota_app.inc"
