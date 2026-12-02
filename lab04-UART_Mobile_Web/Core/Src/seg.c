#include "seg.h"
#include "main.h"

/* 六位数码管挂在 FSMC Bank1 NE3（PG10），16 位写：
 * 高字节 = 位选（0xFE..0xDF 从左到右），低字节 = 共阳段码。
 * 动态扫描由 TIM7 1ms 中断调用 SEG_ScanISR()，6ms 扫完一帧。 */
#define SEG_REG (*(volatile uint16_t *)0x68000000u)

static const uint8_t seg_code[11] = {
    0xC0, 0xF9, 0xA4, 0xB0, 0x99, 0x92, 0x82, 0xF8, 0x80, 0x90, 0xFF /* 10=灭 */
};

static const uint8_t seg_pos[6] = {0xFE, 0xFD, 0xFB, 0xF7, 0xEF, 0xDF};

static volatile uint8_t seg_frame[6] = {10, 10, 10, 10, 10, 10};
static volatile uint8_t seg_idx = 0;
static volatile uint8_t seg_run = 0;   /* FSMC 初始化完成前禁止访问 0x68000000 */

void SEG_Init(void)
{
  uint8_t i;
  for (i = 0; i < 6; i++)
  {
    seg_frame[i] = 10;
  }
  seg_idx = 0;
  seg_run = 1;
}

void SEG_ShowTime(uint8_t hour, uint8_t minute, uint8_t second)
{
  uint32_t primask;

  /* 6 字节整帧更新，避免扫描中断读到“半新半旧”的数字 */
  primask = __get_PRIMASK();
  __disable_irq();
  seg_frame[0] = (uint8_t)(hour / 10u);
  seg_frame[1] = (uint8_t)(hour % 10u);
  seg_frame[2] = (uint8_t)(minute / 10u);
  seg_frame[3] = (uint8_t)(minute % 10u);
  seg_frame[4] = (uint8_t)(second / 10u);
  seg_frame[5] = (uint8_t)(second % 10u);
  __set_PRIMASK(primask);
}

/* 由 TIM7(1ms) 调用，每次点亮一位，6ms 扫完一帧 */
void SEG_ScanISR(void)
{
  uint8_t i, code;

  if (seg_run == 0u)
  {
    return;
  }
  i = seg_idx;
  code = seg_code[seg_frame[i]];
  if (((i == 1u) || (i == 3u)) && (seg_frame[i] < 10u))   /* HH.MM.SS 分隔点 */
  {
    code = (uint8_t)(code & 0x7Fu);   /* 共阳：DP 位拉低点亮 */
  }
  SEG_REG = (uint16_t)(((uint16_t)seg_pos[i] << 8) | code);
  seg_idx = (uint8_t)((i + 1u) % 6u);
}
