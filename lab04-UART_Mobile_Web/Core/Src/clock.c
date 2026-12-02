#include "clock.h"
#include "main.h"
#include <string.h>

static clock_dt_t s_now;
static volatile uint32_t s_sec_ticks;
static uint8_t s_inited;

static const uint8_t s_mdays[12] = {31u, 28u, 31u, 30u, 31u, 30u, 31u, 31u, 30u, 31u, 30u, 31u};

uint8_t CLOCK_IsLeap(uint16_t year)
{
  if (((year % 4u) == 0u) && ((year % 100u) != 0u))
  {
    return 1u;
  }
  return (uint8_t)(((year % 400u) == 0u) ? 1u : 0u);
}

uint8_t CLOCK_DaysInMonth(uint16_t year, uint8_t month)
{
  if ((month < 1u) || (month > 12u))
  {
    return 0u;
  }
  if ((month == 2u) && (CLOCK_IsLeap(year) != 0u))
  {
    return 29u;
  }
  return s_mdays[month - 1u];
}

uint8_t CLOCK_DateIsValid(uint16_t year, uint8_t month, uint8_t day)
{
  uint8_t dim;

  if ((year < 2000u) || (year > 2099u))
  {
    return 0u;
  }
  if ((month < 1u) || (month > 12u))
  {
    return 0u;
  }
  dim = CLOCK_DaysInMonth(year, month);
  if ((day < 1u) || (day > dim))
  {
    return 0u;
  }
  return 1u;
}

/* 坂本（Sakamoto）公式：0=Sunday ... 6=Saturday */
uint8_t CLOCK_WeekdayOf(uint16_t year, uint8_t month, uint8_t day)
{
  static const uint8_t t[12] = {0u, 3u, 2u, 5u, 0u, 3u, 5u, 1u, 4u, 6u, 2u, 4u};
  uint32_t y = (uint32_t)year;
  uint32_t w;

  if ((month < 1u) || (month > 12u))
  {
    return 1u;
  }
  if (month < 3u)
  {
    y -= 1u;
  }
  w = y + (y / 4u) - (y / 100u) + (y / 400u) + (uint32_t)t[month - 1u] + (uint32_t)day;
  w %= 7u;
  return (uint8_t)((w == 0u) ? 7u : w); /* 1=Mon ... 7=Sun */
}

/* 解析 __DATE__（"Dec  1 2026"）与 __TIME__（"14:40:00"），失败返回 0 */
static uint8_t parse_build_time(clock_dt_t *dt)
{
  static const char *mon3 = "JanFebMarAprMayJunJulAugSepOctNovDec";
  const char *d = __DATE__;
  const char *t = __TIME__;
  uint8_t i, mon = 0u;
  uint16_t day, year;

  for (i = 0u; i < 12u; i++)
  {
    if ((d[0] == mon3[i * 3u]) && (d[1] == mon3[i * 3u + 1u]) && (d[2] == mon3[i * 3u + 2u]))
    {
      mon = (uint8_t)(i + 1u);
      break;
    }
  }
  if (mon == 0u)
  {
    return 0u;
  }
  /* d[3]=' '，d[4..5] 两位日期（可能为空格+数字） */
  if ((d[4] == ' ') || (d[4] < '0') || (d[4] > '9'))
  {
    day = (uint16_t)(d[5] - '0');
  }
  else
  {
    day = (uint16_t)((d[4] - '0') * 10 + (d[5] - '0'));
  }
  year = (uint16_t)((d[7] - '0') * 1000 + (d[8] - '0') * 100 + (d[9] - '0') * 10 + (d[10] - '0'));
  if ((t[2] != ':') || (t[5] != ':'))
  {
    return 0u;
  }

  dt->year = year;
  dt->month = mon;
  dt->day = (uint8_t)day;
  dt->hour = (uint8_t)((t[0] - '0') * 10 + (t[1] - '0'));
  dt->minute = (uint8_t)((t[3] - '0') * 10 + (t[4] - '0'));
  dt->second = (uint8_t)((t[6] - '0') * 10 + (t[7] - '0'));
  if (CLOCK_DateIsValid(dt->year, dt->month, dt->day) == 0u)
  {
    return 0u;
  }
  dt->weekday = CLOCK_WeekdayOf(dt->year, dt->month, dt->day);
  return 1u;
}

void CLOCK_Init(void)
{
  clock_dt_t dt;

  memset(&dt, 0, sizeof(dt));
  dt.year = 2024u;
  dt.month = 1u;
  dt.day = 1u;
  dt.hour = 12u;
  dt.weekday = 1u;
  if (parse_build_time(&dt) == 0u)
  {
    dt.year = 2024u;
    dt.month = 1u;
    dt.day = 1u;
    dt.hour = 12u;
    dt.minute = 0u;
    dt.second = 0u;
    dt.weekday = 1u;
  }

  __disable_irq();
  s_now = dt;
  s_sec_ticks = 0u;
  s_inited = 1u;
  __enable_irq();
}

void CLOCK_Get(clock_dt_t *dt)
{
  uint32_t primask;

  primask = __get_PRIMASK();
  __disable_irq();
  *dt = s_now;
  __set_PRIMASK(primask);
}

uint8_t CLOCK_Set(const clock_dt_t *dt)
{
  uint32_t primask;

  if ((dt == NULL) || (CLOCK_DateIsValid(dt->year, dt->month, dt->day) == 0u))
  {
    return 0u;
  }
  if ((dt->hour > 23u) || (dt->minute > 59u) || (dt->second > 59u))
  {
    return 0u;
  }

  primask = __get_PRIMASK();
  __disable_irq();
  s_now = *dt;
  s_now.weekday = CLOCK_WeekdayOf(dt->year, dt->month, dt->day);
  __set_PRIMASK(primask);
  return 1u;
}

static void increment_date(void)
{
  uint8_t dim;

  s_now.weekday = (uint8_t)((s_now.weekday >= 7u) ? 1u : (s_now.weekday + 1u));
  dim = CLOCK_DaysInMonth(s_now.year, s_now.month);
  s_now.day = (uint8_t)(s_now.day + 1u);
  if (s_now.day > dim)
  {
    s_now.day = 1u;
    s_now.month = (uint8_t)(s_now.month + 1u);
    if (s_now.month > 12u)
    {
      s_now.month = 1u;
      s_now.year = (uint16_t)(s_now.year + 1u);
    }
  }
}

void CLOCK_Tick1s(void)
{
  if (s_inited == 0u)
  {
    return;
  }

  s_sec_ticks++;
  s_now.second = (uint8_t)(s_now.second + 1u);
  if (s_now.second > 59u)
  {
    s_now.second = 0u;
    s_now.minute = (uint8_t)(s_now.minute + 1u);
    if (s_now.minute > 59u)
    {
      s_now.minute = 0u;
      s_now.hour = (uint8_t)(s_now.hour + 1u);
      if (s_now.hour > 23u)
      {
        s_now.hour = 0u;
        increment_date();
      }
    }
  }
}
