#include "app.h"
#include "clock.h"
#include "dht11.h"
#include "keys.h"
#include "seg.h"
#include "tim.h"
#include "ui.h"
#include <stdio.h>
#include <string.h>

/* ============================================================================
 * 应用层：串口业务协议 + 采样调度 + 本地界面
 *
 * 上行（板 -> 电脑，ASCII 行，\r\n 结尾）：
 *   ENV,<seq>,<YYYY-MM-DD HH:MM:SS>,<temp>,<humi>      每次有效采样一条
 *   ERR,SENSOR,<YYYY-MM-DD HH:MM:SS>,<pin>,<reason>    采样失败（保留上次读数）
 *   ACK,BOOT,<fw>,<build> / ACK,RESYNC                 上电 / 0xFF 探测应答
 *   TIME,OK,<datetime> / TIME,ERR,<reason>             校时帧处理结果
 *
 * 下行（电脑 -> 板）：7 字节无帧头校时帧
 *   [YY][MM][DD][hh][mm][ss][CK]，YY=年份-2000，CK=(前 6 字节和)&0xFF
 *   上位机发帧前先发 0xFF 探测：空闲态收到 0xFF 回 ACK,RESYNC 并清空组包；
 *   组帧中途收到 0xFF 静默清空（0xFF 不可能是任何合法字段）。
 * ==========================================================================*/

#define RX_RING 512u
#define SAMPLE_PERIOD_MS 2000u
#define UI_PERIOD_MS 50u
#define PROBE_BYTE 0xFFu
#define FRAME_LEN 7u

/* T7 传感器故障注入（只允许在“测试副本”里打开）：
 *   在测试副本的 Keil 工程 Options→C/C++→Define 里加 DHT_FAULT_INJECT=1，
 *   重新编译下载后，先正常采样 DHT_FAULT_INJECT_AFTER 次（默认 3 次，便于先拿到真实样本），
 *   之后每次采样都按失败处理（LCD 保留旧值并显示 ERR，上位机先“传感器异常”再“过期”）。
 *   取证完成后必须从测试副本改回 0/删除该宏，重新编译下载正式固件。
 *   正式固件默认 0，不改变真实测量链路。 */
#ifndef DHT_FAULT_INJECT
#define DHT_FAULT_INJECT 0
#endif
#ifndef DHT_FAULT_INJECT_AFTER
#define DHT_FAULT_INJECT_AFTER 3
#endif


static UART_HandleTypeDef *s_uart;
static uint8_t s_rx_byte;
static volatile uint8_t s_ring[RX_RING];
static volatile uint16_t s_head;
static volatile uint16_t s_tail;

static clock_dt_t s_clock;         /* 主循环时间快照 */
static int16_t s_temp_x10;         /* 最近一次有效读数（失败时保留） */
static uint16_t s_humi_x10;        /* 最近一次有效读数（失败时保留） */
static uint8_t s_dht_ok;           /* 本次采样是否有效 */
static uint8_t s_dht_has;          /* 是否成功读到过 */
static uint8_t s_sync_has;
static uint8_t s_sync_ok;
static uint8_t s_sync_h, s_sync_m, s_sync_s;
static uint32_t s_env_seq;

static uint32_t s_next_sample;
static uint32_t s_next_ui;
static uint8_t s_last_sec = 0xFFu;

static uint8_t s_frame[FRAME_LEN];
static uint8_t s_frame_len;

#if DHT_FAULT_INJECT
static uint16_t s_fault_left = DHT_FAULT_INJECT_AFTER;
#endif

static void build_ui_state(ui_state_t *st);

/* ---------------- 串口收发 ---------------- */

static void send_str(const char *s)
{
  HAL_UART_Transmit(s_uart, (uint8_t *)s, (uint16_t)strlen(s), 200u);
}

void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart)
{
  if (huart->Instance == USART1)
  {
    uint16_t nxt = (uint16_t)((s_head + 1u) % RX_RING);
    if (nxt != s_tail)
    {
      s_ring[s_head] = s_rx_byte;
      s_head = nxt;
    }
    HAL_UART_Receive_IT(huart, &s_rx_byte, 1u);
  }
}

void HAL_UART_ErrorCallback(UART_HandleTypeDef *huart)
{
  if (huart->Instance == USART1)
  {
    HAL_UART_Receive_IT(huart, &s_rx_byte, 1u);
  }
}

/* ---------------- 文本格式化 ---------------- */

static void fmt_dt(char *buf, size_t n, const clock_dt_t *dt)
{
  snprintf(buf, n, "%04u-%02u-%02u %02u:%02u:%02u",
           (unsigned)dt->year, (unsigned)dt->month, (unsigned)dt->day,
           (unsigned)dt->hour, (unsigned)dt->minute, (unsigned)dt->second);
}

static void fmt_temp(char *buf, size_t n, int16_t v)
{
  if (v < 0)
  {
    uint16_t a = (uint16_t)(-v);
    snprintf(buf, n, "-%u.%u", (unsigned)(a / 10u), (unsigned)(a % 10u));
  }
  else
  {
    snprintf(buf, n, "%u.%u", (unsigned)(v / 10), (unsigned)(v % 10));
  }
}

/* ---------------- 上行消息 ---------------- */

static void send_env(void)
{
  char tbuf[24];
  char temp[12];
  char buf[80];
  unsigned temp_u;

  s_env_seq++;
  fmt_dt(tbuf, sizeof(tbuf), &s_clock);
  fmt_temp(temp, sizeof(temp), s_temp_x10);
  temp_u = (unsigned)s_humi_x10;
  snprintf(buf, sizeof(buf), "ENV,%lu,%s,%s,%u.%u\r\n",
           (unsigned long)s_env_seq, tbuf, temp, temp_u / 10u, temp_u % 10u);
  send_str(buf);
}

static void send_sensor_err(dht_status_t st)
{
  char tbuf[24];
  char buf[80];
  const char *reason = (st == DHT_ERR_CHECKSUM) ? "checksum" : "no_response";

  fmt_dt(tbuf, sizeof(tbuf), &s_clock);
  snprintf(buf, sizeof(buf), "ERR,SENSOR,%s,%s,%s\r\n", tbuf, DHT_ActivePinName(), reason);
  send_str(buf);
}

/* ---------------- 7 字节校时帧 ---------------- */

static void handle_time_frame(const uint8_t *f)
{
  uint16_t year = (uint16_t)(2000u + f[0]);
  uint8_t month = f[1];
  uint8_t day = f[2];
  uint8_t hour = f[3];
  uint8_t minute = f[4];
  uint8_t second = f[5];
  uint8_t ck = (uint8_t)(f[0] + f[1] + f[2] + f[3] + f[4] + f[5]);
  clock_dt_t dt;
  char tbuf[24];
  char buf[48];
  ui_state_t st;

  if (ck != f[6])
  {
    send_str("TIME,ERR,bad_checksum\r\n");
    return;
  }
  if (CLOCK_DateIsValid(year, month, day) == 0u)
  {
    send_str("TIME,ERR,bad_date\r\n");   /* 非法完整日期：拒绝更新，原时钟不动 */
    return;
  }
  if ((hour > 23u) || (minute > 59u) || (second > 59u))
  {
    send_str("TIME,ERR,bad_time\r\n");
    return;
  }

  dt.year = year;
  dt.month = month;
  dt.day = day;
  dt.hour = hour;
  dt.minute = minute;
  dt.second = second;
  dt.weekday = CLOCK_WeekdayOf(year, month, day);
  if (CLOCK_Set(&dt) == 0u)
  {
    send_str("TIME,ERR,bad_date\r\n");
    return;
  }

  TIM6_ResetPhase();              /* 下一次秒中断对齐到新时间 +1s */
  s_clock = dt;
  s_sync_has = 1u;
  s_sync_ok = 1u;
  s_sync_h = hour;
  s_sync_m = minute;
  s_sync_s = second;

  fmt_dt(tbuf, sizeof(tbuf), &dt);
  snprintf(buf, sizeof(buf), "TIME,OK,%s\r\n", tbuf);
  send_str(buf);

  SEG_ShowTime(hour, minute, second);
  build_ui_state(&st);
  UI_Update(&st);
}

static void process_rx(void)
{
  while (s_tail != s_head)
  {
    uint8_t b = s_ring[s_tail];
    s_tail = (uint16_t)((s_tail + 1u) % RX_RING);

    if (b == PROBE_BYTE)
    {
      /* 0xFF 只可能是上位机的探测/重同步信号：清空组包。
       * 空闲态收到要回 ACK,RESYNC，让上位机确知边界已复位；
       * 组帧中途收到静默清空，上位机会重试探测。 */
      if (s_frame_len == 0u)
      {
        send_str("ACK,RESYNC\r\n");
      }
      s_frame_len = 0u;
      continue;
    }

    if (s_frame_len == 0u)
    {
      if (b > 99u)   /* YY 字段合法范围 00..99，其余字节不可能成为帧首 */
      {
        continue;
      }
      s_frame[0] = b;
      s_frame_len = 1u;
    }
    else
    {
      s_frame[s_frame_len] = b;
      s_frame_len++;
      if (s_frame_len >= FRAME_LEN)
      {
        s_frame_len = 0u;
        handle_time_frame(s_frame);
      }
    }
  }
}

/* ---------------- 采样与按键 ---------------- */

static void build_ui_state(ui_state_t *st)
{
  memset(st, 0, sizeof(*st));
  st->year = s_clock.year;
  st->month = s_clock.month;
  st->day = s_clock.day;
  st->hour = s_clock.hour;
  st->minute = s_clock.minute;
  st->second = s_clock.second;
  st->weekday = s_clock.weekday;
  st->temp_x10 = s_temp_x10;
  st->humi_x10 = s_humi_x10;
  st->dht_ok = s_dht_ok;
  st->dht_has = s_dht_has;
  st->env_seq = s_env_seq;
  st->sync_has = s_sync_has;
  st->sync_ok = s_sync_ok;
  st->sync_h = s_sync_h;
  st->sync_m = s_sync_m;
  st->sync_s = s_sync_s;
}

static void do_sample(void)
{
  int16_t t = 0;
  uint16_t h = 0;
  dht_status_t rs;
  ui_state_t st;

#if DHT_FAULT_INJECT
  if (s_fault_left == 0u)
  {
    rs = DHT_ERR_TIMEOUT;   /* T7 测试副本注入：之后每次采样都失败，验证“保留旧值 + 标错 + 7s 过期” */
  }
  else
  {
    rs = DHT_Read(&t, &h);
    if (rs == DHT_OK)
    {
      s_fault_left--;
    }
  }
#else
  rs = DHT_Read(&t, &h);
#endif
  CLOCK_Get(&s_clock);

  if (rs == DHT_OK)
  {
    s_temp_x10 = t;
    s_humi_x10 = h;
    s_dht_ok = 1u;
    s_dht_has = 1u;
    send_env();
  }
  else
  {
    /* 保留上次有效读数与时间，仅把状态标成异常（T7） */
    s_dht_ok = 0u;
    send_sensor_err(rs);
  }

  build_ui_state(&st);
  UI_Update(&st);
  SEG_ShowTime(s_clock.hour, s_clock.minute, s_clock.second);
}

static void handle_keys(void)
{
  uint8_t ev = KEYS_Poll();
  clock_dt_t dt;
  ui_state_t st;

  if (ev == 0u)
  {
    return;
  }

  CLOCK_Get(&dt);
  if ((ev & KEY_EVENT_K1) != 0u)
  {
    dt.hour = (uint8_t)((dt.hour + 1u) % 24u);      /* K1：小时 +1 */
  }
  if ((ev & KEY_EVENT_K2) != 0u)
  {
    dt.minute = (uint8_t)((dt.minute + 1u) % 60u);  /* K2：分钟 +1 */
  }
  if ((ev & KEY_EVENT_K3) != 0u)
  {
    dt.second = 0u;                                 /* K3：秒清零（对表） */
  }
  if (CLOCK_Set(&dt) != 0u)
  {
    TIM6_ResetPhase();
    s_clock = dt;
    SEG_ShowTime(dt.hour, dt.minute, dt.second);
    build_ui_state(&st);
    UI_Update(&st);
  }
}

/* ---------------- 生命周期 ---------------- */

void App_Init(UART_HandleTypeDef *huart)
{
  char buf[80];
  clock_dt_t dt;
  ui_state_t st;

  s_uart = huart;
  s_head = 0u;
  s_tail = 0u;
  s_frame_len = 0u;
  s_temp_x10 = 0;
  s_humi_x10 = 0u;
  s_dht_ok = 0u;
  s_dht_has = 0u;
  s_sync_has = 0u;
  s_sync_ok = 0u;
  s_sync_h = 0u;
  s_sync_m = 0u;
  s_sync_s = 0u;
  s_env_seq = 0u;

  CLOCK_Get(&dt);
  s_clock = dt;
  SEG_ShowTime(dt.hour, dt.minute, dt.second);

  UI_Init();
  build_ui_state(&st);
  UI_Update(&st);

  HAL_UART_Receive_IT(s_uart, &s_rx_byte, 1u);

  /* 上电消息：电脑据此识别固件版本；串口助手也用它确认板子活着 */
  snprintf(buf, sizeof(buf), "ACK,BOOT,NetEnv_Lab v1.0,%s %s\r\n", __DATE__, __TIME__);
  send_str(buf);

  s_next_sample = HAL_GetTick();       /* 上电立即采一次，之后每 2s */
  s_next_ui = HAL_GetTick();
  s_last_sec = 0xFFu;
}

void App_Process(void)
{
  ui_state_t st;

  process_rx();
  handle_keys();
  CLOCK_Get(&s_clock);

  if ((int32_t)(HAL_GetTick() - s_next_sample) >= 0)
  {
    s_next_sample += SAMPLE_PERIOD_MS;
    if ((int32_t)(HAL_GetTick() - s_next_sample) >= 0)
    {
      s_next_sample = HAL_GetTick() + SAMPLE_PERIOD_MS;  /* 落后太多则重新对齐 */
    }
    do_sample();
  }

  if (s_clock.second != s_last_sec)
  {
    s_last_sec = s_clock.second;
    SEG_ShowTime(s_clock.hour, s_clock.minute, s_clock.second);
    HAL_GPIO_TogglePin(LED2_GPIO_Port, LED2_Pin);       /* 1Hz 心跳 */
  }

  if ((HAL_GetTick() - s_next_ui) >= UI_PERIOD_MS)
  {
    s_next_ui = HAL_GetTick();
    build_ui_state(&st);
    UI_Update(&st);
  }
}
