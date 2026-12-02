#ifndef CLOCK_H
#define CLOCK_H

#include <stdint.h>

/* ============================================================================
 * 软件时钟（TIM6 1Hz 中断驱动）
 *
 * 设计要求（见实验要求“功能边界”）：
 *   - 基础版不使用 RTC；复位后时间回到初值（本工程取编译时刻）；
 *   - 断电不保持；
 *   - 日期/时间/星期由本模块统一维护，跨日、跨月、闰年都正确处理。
 * ==========================================================================*/

typedef struct
{
  uint16_t year;    /* 2000 ~ 2099 */
  uint8_t  month;   /* 1 ~ 12 */
  uint8_t  day;     /* 1 ~ 31 */
  uint8_t  hour;    /* 0 ~ 23 */
  uint8_t  minute;  /* 0 ~ 59 */
  uint8_t  second;  /* 0 ~ 59 */
  uint8_t  weekday; /* 1=Mon ... 7=Sun */
} clock_dt_t;

/* 上电初始化：初值取本固件的编译时刻（__DATE__/__TIME__），失败回落到 2024-01-01 12:00:00 */
void CLOCK_Init(void);

/* 读当前时间（临界区保护，可在任意上下文调用） */
void CLOCK_Get(clock_dt_t *dt);

/* 写时间：先做完整合法性检查（年份 2000~2099、月份、闰年日、时分秒范围），
 * 合法返回 1 并写入；非法返回 0 且不修改现有时间。星期由本函数重新计算。 */
uint8_t CLOCK_Set(const clock_dt_t *dt);

/* TIM6 周期 1s 中断里调用：秒 +1，必要时进位（分/时/日/月/年/星期） */
void CLOCK_Tick1s(void);

/* 合法性工具函数 */
uint8_t CLOCK_IsLeap(uint16_t year);
uint8_t CLOCK_DaysInMonth(uint16_t year, uint8_t month);
uint8_t CLOCK_DateIsValid(uint16_t year, uint8_t month, uint8_t day);
uint8_t CLOCK_WeekdayOf(uint16_t year, uint8_t month, uint8_t day); /* 1=Mon ... 7=Sun */

#endif /* CLOCK_H */
