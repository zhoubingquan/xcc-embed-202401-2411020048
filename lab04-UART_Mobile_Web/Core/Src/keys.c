#include "keys.h"
#include "main.h"

#define KEY_NUM 3u
#define KEY_DEBOUNCE_MS 20u

static const uint16_t s_pin[KEY_NUM] = {K1_Pin, K2_Pin, K3_Pin};
static GPIO_TypeDef *const s_port[KEY_NUM] = {K1_GPIO_Port, K2_GPIO_Port, K3_GPIO_Port};
static uint8_t s_stable[KEY_NUM];
static uint8_t s_count[KEY_NUM];
static volatile uint8_t s_events;

static uint8_t read_pressed(uint8_t i)
{
  return (uint8_t)((HAL_GPIO_ReadPin(s_port[i], s_pin[i]) == GPIO_PIN_RESET) ? 1u : 0u);
}

void KEYS_Init(void)
{
  uint8_t i;

  for (i = 0u; i < KEY_NUM; i++)
  {
    s_stable[i] = read_pressed(i);
    s_count[i] = 0u;
  }
  s_events = 0u;
}

void KEYS_Scan1ms(void)
{
  uint8_t i;

  for (i = 0u; i < KEY_NUM; i++)
  {
    uint8_t raw = read_pressed(i);

    if (raw == s_stable[i])
    {
      s_count[i] = 0u;
      continue;
    }
    s_count[i]++;
    if (s_count[i] >= KEY_DEBOUNCE_MS)
    {
      s_count[i] = 0u;
      s_stable[i] = raw;
      if (raw != 0u) /* 按下沿（低电平有效） */
      {
        s_events |= (uint8_t)(1u << i);
      }
    }
  }
}

uint8_t KEYS_Poll(void)
{
  uint8_t ev;
  uint32_t primask;

  primask = __get_PRIMASK();
  __disable_irq();
  ev = s_events;
  s_events = 0u;
  __set_PRIMASK(primask);
  return ev;
}
