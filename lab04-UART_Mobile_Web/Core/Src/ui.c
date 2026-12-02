#include "ui.h"
#include "dht11.h"
#include "lcd.h"
#include <stdio.h>
#include <string.h>

/* 界面版式（320x240 横屏）：
 *   白底上半区：标题 / 大字时间（黄绿高亮块）/ 日期+星期
 *   蓝底下半区：Temp / Humi / ENV 计数 / SYNC 状态 / DHT11 状态 / 引脚
 * 采用“字段级缓存 + 只在内容/状态变化时重画”，避免整屏闪烁。 */

#define C_INK   0x01B4u   /* 深蓝字 */
#define C_LIME  0x9E60u   /* 黄绿高亮块 */

#define X_TEXT 16

#define Y_TITLE 18
#define Y_TIME  40        /* 高亮块顶部，块高 40 */
#define Y_DATE  90
#define Y_SEP   108       /* 白/蓝分界 */
#define Y_TEMP  116
#define Y_HUMI  140
#define Y_ENV   164
#define Y_SYNC  176
#define Y_DHT   200
#define Y_PIN   216

#define TIME_BOX_X 88
#define TIME_BOX_W 144
#define TIME_TXT_X 96

static char c_date[32];
static char c_time[16];
static char c_temp[24];
static char c_humi[24];
static char c_env[24];
static char c_sync[28];
static char c_dht[28];
static char c_pin[24];
static uint8_t s_mode = 0xFFu;

static void field8(uint16_t y, char *cache, size_t cap, const char *s,
                   uint16_t fg, uint16_t bg)
{
  if (strncmp(cache, s, cap) == 0)
  {
    return;
  }
  strncpy(cache, s, cap - 1u);
  cache[cap - 1u] = '\0';
  LCD_FillRect(0, y, LCD_W, 16, bg);
  LCD_Text8(X_TEXT, y, s, fg, bg);
}

static void field8c(uint16_t y, char *cache, size_t cap, const char *s,
                    uint16_t fg, uint16_t bg)
{
  if (strncmp(cache, s, cap) == 0)
  {
    return;
  }
  strncpy(cache, s, cap - 1u);
  cache[cap - 1u] = '\0';
  LCD_FillRect(0, y, LCD_W, 16, bg);
  LCD_Text8Center(y, s, fg, bg);
}

static void field_time(const char *s)
{
  if (strncmp(c_time, s, sizeof(c_time)) == 0)
  {
    return;
  }
  strncpy(c_time, s, sizeof(c_time) - 1u);
  c_time[sizeof(c_time) - 1u] = '\0';
  LCD_FillRect(TIME_BOX_X, Y_TIME, TIME_BOX_W, 40, C_LIME);
  LCD_Text16(TIME_TXT_X, Y_TIME + 4u, s, C_RED, C_LIME);
}

void UI_Init(void)
{
  memset(c_date, 0, sizeof(c_date));
  memset(c_time, 0, sizeof(c_time));
  memset(c_temp, 0, sizeof(c_temp));
  memset(c_humi, 0, sizeof(c_humi));
  memset(c_env, 0, sizeof(c_env));
  memset(c_sync, 0, sizeof(c_sync));
  memset(c_dht, 0, sizeof(c_dht));
  memset(c_pin, 0, sizeof(c_pin));
  s_mode = 0xFFu;

  LCD_Fill(C_WHITE);
  LCD_FillRect(0, Y_SEP, LCD_W, LCD_H - Y_SEP, C_BLUE);
  LCD_Text8Center(Y_TITLE, "USART1 Gateway + DHT11", C_INK, C_WHITE);
}

void UI_Update(const ui_state_t *st)
{
  static const char *wd[8] = {"", "Monday", "Tuesday", "Wednesday", "Thursday",
                              "Friday", "Saturday", "Sunday"};
  char buf[48];
  uint8_t w = st->weekday;
  uint8_t mode;

  /* 0 = 采样正常且有值；1 = 采样异常（保留旧值）；2 = 还没有任何有效值 */
  if (st->dht_ok != 0u)
  {
    mode = 0u;
  }
  else if (st->dht_has != 0u)
  {
    mode = 1u;
  }
  else
  {
    mode = 2u;
  }
  if (mode != s_mode)
  {
    s_mode = mode;
    memset(c_date, 0, sizeof(c_date));
    memset(c_time, 0, sizeof(c_time));
    memset(c_temp, 0, sizeof(c_temp));
    memset(c_humi, 0, sizeof(c_humi));
    memset(c_env, 0, sizeof(c_env));
    memset(c_sync, 0, sizeof(c_sync));
    memset(c_dht, 0, sizeof(c_dht));
    memset(c_pin, 0, sizeof(c_pin));
  }

  if ((w < 1u) || (w > 7u))
  {
    w = 1u;
  }

  snprintf(buf, sizeof(buf), "%04u-%02u-%02u   %s", (unsigned)st->year,
           (unsigned)st->month, (unsigned)st->day, wd[w]);
  field8c(Y_DATE, c_date, sizeof(c_date), buf, C_INK, C_WHITE);

  snprintf(buf, sizeof(buf), "%02u:%02u:%02u", (unsigned)st->hour,
           (unsigned)st->minute, (unsigned)st->second);
  field_time(buf);

  if (st->dht_has != 0u)
  {
    uint16_t t = (uint16_t)((st->temp_x10 < 0) ? (uint16_t)(-st->temp_x10) : (uint16_t)st->temp_x10);

    snprintf(buf, sizeof(buf), "Temp : %s%u.%u C", (st->temp_x10 < 0) ? "-" : "",
             (unsigned)(t / 10u), (unsigned)(t % 10u));
    field8(Y_TEMP, c_temp, sizeof(c_temp), buf,
           (mode == 0u) ? C_WHITE : C_ORANGE, C_BLUE);

    snprintf(buf, sizeof(buf), "Humi : %u.%u %%RH", (unsigned)(st->humi_x10 / 10u),
             (unsigned)(st->humi_x10 % 10u));
    field8(Y_HUMI, c_humi, sizeof(c_humi), buf,
           (mode == 0u) ? C_WHITE : C_ORANGE, C_BLUE);
  }
  else
  {
    field8(Y_TEMP, c_temp, sizeof(c_temp), "Temp : --.- C", C_WHITE, C_BLUE);
    field8(Y_HUMI, c_humi, sizeof(c_humi), "Humi : --.- %RH", C_WHITE, C_BLUE);
  }

  snprintf(buf, sizeof(buf), "ENV: %lu", (unsigned long)st->env_seq);
  field8(Y_ENV, c_env, sizeof(c_env), buf, C_WHITE, C_BLUE);

  if (st->sync_has != 0u)
  {
    snprintf(buf, sizeof(buf), "SYNC: %02u:%02u:%02u OK", (unsigned)st->sync_h,
             (unsigned)st->sync_m, (unsigned)st->sync_s);
    field8(Y_SYNC, c_sync, sizeof(c_sync), buf, C_CYAN, C_BLUE);
  }
  else
  {
    field8(Y_SYNC, c_sync, sizeof(c_sync), "SYNC: --:--:--", C_GRAY, C_BLUE);
  }

  if (mode == 2u)
  {
    field8(Y_DHT, c_dht, sizeof(c_dht), "DHT11: -- (probing)", C_GRAY, C_BLUE);
  }
  else if (mode == 1u)
  {
    field8(Y_DHT, c_dht, sizeof(c_dht), "DHT11: ERR (keep last)", C_RED, C_BLUE);
  }
  else
  {
    field8(Y_DHT, c_dht, sizeof(c_dht), "DHT11: OK", C_WHITE, C_BLUE);
  }

  snprintf(buf, sizeof(buf), "PIN: %s", DHT_ActivePinName());
  field8(Y_PIN, c_pin, sizeof(c_pin), buf, C_GRAY, C_BLUE);
}
