#ifndef UI_H
#define UI_H

#include <stdint.h>

typedef struct
{
  uint16_t year;
  uint8_t month;
  uint8_t day;
  uint8_t hour;
  uint8_t minute;
  uint8_t second;
  uint8_t weekday;      /* 1=Mon ... 7=Sun */
  int16_t temp_x10;     /* 0.1 摄氏度（最近一次有效值） */
  uint16_t humi_x10;    /* 0.1 %RH（最近一次有效值） */
  uint8_t dht_ok;       /* 本次采样是否有效 */
  uint8_t dht_has;      /* 是否曾经读到过有效值 */
  uint32_t env_seq;     /* 已发出的 ENV 条数 */
  uint8_t sync_has;     /* 是否收到过合法校时 */
  uint8_t sync_ok;
  uint8_t sync_h;
  uint8_t sync_m;
  uint8_t sync_s;
} ui_state_t;

void UI_Init(void);
void UI_Update(const ui_state_t *st);

#endif /* UI_H */
