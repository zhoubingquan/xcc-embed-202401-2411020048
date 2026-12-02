#ifndef TIM_H
#define TIM_H

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

/* TIM6：APB1 定时器时钟 84MHz / 8400 / 10000 = 1Hz，作为软件时钟秒中断（本实验不使用 RTC）
 * TIM7：APB1 定时器时钟 84MHz / 84 / 1000   = 1kHz，数码管动态扫描 + 按键 1ms 扫描 */
extern TIM_HandleTypeDef htim6;
extern TIM_HandleTypeDef htim7;

void MX_TIM6_Init(void);
void MX_TIM7_Init(void);

/* 校时/按键调时成功后调用：把 TIM6 计数器清零，
 * 使“下一次秒中断”恰好在新时间 +1s，避免 0~1s 的相位误差。 */
void TIM6_ResetPhase(void);

#ifdef __cplusplus
}
#endif

#endif /* TIM_H */
