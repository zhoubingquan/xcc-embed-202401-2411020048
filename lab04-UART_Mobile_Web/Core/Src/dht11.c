#include "dht11.h"
#include "main.h"

/* 板载 DHT11 的数据脚各板不同，星火 F407 丝印为 PC13（备份域 IO，速度必须 ≤2MHz）。
 * 上电后按顺序逐个探测：读到合法数据即锁定该脚；连续 3 次失败则重新探测。
 * 想固定引脚：只保留下表里对应的一行即可。 */
typedef struct
{
  GPIO_TypeDef *port;
  uint16_t pin;
  uint8_t slow;          /* 1 = 只能用低速（PC13/PC14/PC15） */
  const char *name;
} dht_pin_t;

static const dht_pin_t cand[] = {
    {GPIOC, GPIO_PIN_13, 1, "PC13"},
    {GPIOG, GPIO_PIN_9, 0, "PG9"},
    {GPIOG, GPIO_PIN_13, 0, "PG13"},
};
#define NCAND (sizeof(cand) / sizeof(cand[0]))

static uint32_t cyc_per_us;
static uint8_t s_active = 0xFFu;   /* 0xFF = 尚未确定 */
static uint8_t s_probe = 0;        /* 下一轮从哪个候选开始 */
static uint8_t s_fail = 0;

static inline uint8_t pin_level(const dht_pin_t *c)
{
  return (c->port->IDR & c->pin) ? 1u : 0u;
}

static void pin_out(const dht_pin_t *c)
{
  GPIO_InitTypeDef g = {0};
  g.Pin = c->pin;
  g.Mode = GPIO_MODE_OUTPUT_PP;
  g.Pull = GPIO_NOPULL;
  g.Speed = c->slow ? GPIO_SPEED_FREQ_LOW : GPIO_SPEED_FREQ_HIGH;
  HAL_GPIO_Init(c->port, &g);
}

static void pin_in(const dht_pin_t *c)
{
  GPIO_InitTypeDef g = {0};
  g.Pin = c->pin;
  g.Mode = GPIO_MODE_INPUT;
  g.Pull = GPIO_PULLUP;
  g.Speed = c->slow ? GPIO_SPEED_FREQ_LOW : GPIO_SPEED_FREQ_HIGH;
  HAL_GPIO_Init(c->port, &g);
}

/* 等到引脚不再是 lvl；超时返回 0。
 * 双判据：DWT 计数为主，spins 兜底，防止 CYCCNT 停走时死等 */
static uint8_t wait_level(const dht_pin_t *c, uint8_t lvl, uint32_t timeout_us)
{
  uint32_t t0 = DWT->CYCCNT;
  uint32_t limit = timeout_us * cyc_per_us;
  uint32_t spins = 0;

  while (pin_level(c) == lvl)
  {
    if ((DWT->CYCCNT - t0) > limit || ++spins > 2000000u)
    {
      return 0;
    }
  }
  return 1;
}

void DHT_Init(void)
{
  uint8_t i;

  __HAL_RCC_GPIOC_CLK_ENABLE();
  __HAL_RCC_GPIOG_CLK_ENABLE();

  CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
  DWT->CYCCNT = 0;
  DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;
  cyc_per_us = SystemCoreClock / 1000000u;

  for (i = 0; i < NCAND; i++)
  {
    pin_in(&cand[i]);
  }
}

/* 兼容 DHT11 与 DHT22/AM2302：
 * DHT22 湿度是 16 位 0.1% 单位（<=1000），DHT11 湿度是整数放在高字节 */
static dht_status_t read_raw(const dht_pin_t *c, int16_t *temp_x10, uint16_t *humi_x10)
{
  uint8_t b[5] = {0, 0, 0, 0, 0};
  uint8_t i, j;
  uint32_t t0, t1, hi_us;
  uint16_t rh, rt;

  pin_out(c);
  HAL_GPIO_WritePin(c->port, c->pin, GPIO_PIN_RESET);
  HAL_Delay(18);                          /* 起始信号：拉低 >= 18ms */
  HAL_GPIO_WritePin(c->port, c->pin, GPIO_PIN_SET);
  pin_in(c);

  if (!wait_level(c, 1, 150)) return DHT_ERR_TIMEOUT;  /* 传感器拉低应答 */
  if (!wait_level(c, 0, 150)) return DHT_ERR_TIMEOUT;  /* 80us 低 */
  if (!wait_level(c, 1, 150)) return DHT_ERR_TIMEOUT;  /* 80us 高 */

  for (i = 0; i < 5; i++)
  {
    for (j = 0; j < 8; j++)
    {
      if (!wait_level(c, 0, 120)) return DHT_ERR_TIMEOUT; /* 每 bit 先 50us 低 */
      t0 = DWT->CYCCNT;
      if (!wait_level(c, 1, 120)) return DHT_ERR_TIMEOUT; /* 高电平结束 */
      t1 = DWT->CYCCNT;
      hi_us = (t1 - t0) / cyc_per_us;                  /* 0=26~28us, 1=70us */
      b[i] = (uint8_t)((b[i] << 1) | ((hi_us > 48u) ? 1u : 0u));
    }
  }

  if ((uint8_t)(b[0] + b[1] + b[2] + b[3]) != b[4])
  {
    return DHT_ERR_CHECKSUM;
  }

  rh = (uint16_t)(((uint16_t)b[0] << 8) | b[1]);
  rt = (uint16_t)(((uint16_t)b[2] << 8) | b[3]);

  if (rh <= 1000u)                        /* DHT22：0.1 单位 */
  {
    *humi_x10 = rh;
    *temp_x10 = (rt & 0x8000u) ? -(int16_t)(rt & 0x7FFFu) : (int16_t)rt;
  }
  else                                    /* DHT11：整数 */
  {
    *humi_x10 = (uint16_t)(b[0] * 10u);
    *temp_x10 = (int16_t)(b[2] * 10);
  }
  return DHT_OK;
}

dht_status_t DHT_Read(int16_t *temp_x10, uint16_t *humi_x10)
{
  dht_status_t st;

  if (cyc_per_us == 0u)
  {
    return DHT_ERR_TIMEOUT;
  }

  if (s_active == 0xFFu)                  /* 未锁定：每轮只试一个脚，避免长时间阻塞 */
  {
    uint8_t i = (uint8_t)(s_probe % NCAND);
    st = read_raw(&cand[i], temp_x10, humi_x10);
    if (st == DHT_OK)
    {
      s_active = i;
      s_fail = 0;
      return DHT_OK;
    }
    s_probe = (uint8_t)((i + 1u) % NCAND);
    return st;
  }

  st = read_raw(&cand[s_active], temp_x10, humi_x10);
  if (st == DHT_OK)
  {
    s_fail = 0;
    return DHT_OK;
  }
  if (++s_fail >= 3u)                     /* 连续失败：可能换板/掉了，重新探测 */
  {
    s_active = 0xFFu;
    s_fail = 0;
    s_probe = 0;
  }
  return st;
}

uint8_t DHT_IsDetected(void)
{
  return (uint8_t)(s_active != 0xFFu);
}

const char *DHT_ActivePinName(void)
{
  return (s_active == 0xFFu) ? "--" : cand[s_active].name;
}
