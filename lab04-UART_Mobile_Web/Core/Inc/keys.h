#ifndef KEYS_H
#define KEYS_H

#include <stdint.h>

/* 板载按键（星火 F407：K1=PE0、K2=PE1、K3=PE2，低有效、内部上拉）
 * 由 TIM7 1ms 中断扫描做 20ms 消抖，主循环用 KEYS_Poll 取出“按下沿”事件。
 * 本实验用途：按键调时（K1 小时+1，K2 分钟+1，K3 秒清零）。 */

#define KEY_EVENT_K1 0x01u
#define KEY_EVENT_K2 0x02u
#define KEY_EVENT_K3 0x04u

void KEYS_Init(void);
void KEYS_Scan1ms(void);   /* 由 TIM7 1ms 中断调用 */
uint8_t KEYS_Poll(void);   /* 返回并清除累计事件位（KEY_EVENT_xxx） */

#endif /* KEYS_H */
