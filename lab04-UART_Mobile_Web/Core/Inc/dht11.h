#ifndef DHT11_H
#define DHT11_H

#include <stdint.h>

/* 数据脚候选表在 dht11.c 顶部（默认 PC13 → PG9 → PG13 自动探测） */
typedef enum
{
  DHT_OK = 0,
  DHT_ERR_TIMEOUT = 1,
  DHT_ERR_CHECKSUM = 2
} dht_status_t;

void DHT_Init(void);
dht_status_t DHT_Read(int16_t *temp_x10, uint16_t *humi_x10);
uint8_t DHT_IsDetected(void);
const char *DHT_ActivePinName(void);

#endif
