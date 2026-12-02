/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : main.c
  * @brief          : Main program body
  ******************************************************************************
  * @attention
  *
  * Copyright (c) 2026 STMicroelectronics.
  * All rights reserved.
  *
  * This software is licensed under terms that can be found in the LICENSE file
  * in the root directory of this software component.
  * If no LICENSE file comes with this software, it is provided AS-IS.
  *
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "main.h"
#include "tim.h"
#include "gpio.h"

/* Private includes ----------------------------------------------------------*/
/* USER CODE BEGIN Includes */

/* USER CODE END Includes */

/* Private typedef -----------------------------------------------------------*/
/* USER CODE BEGIN PTD */

/* USER CODE END PTD */

/* Private define ------------------------------------------------------------*/
/* USER CODE BEGIN PD */
#define PWM_FULL           1000u   /* TIM10 ARR+1，比较值满量程 */
#define PWM_MAX_CCR        (PWM_FULL - 1u)
#define PWM_HALF_CCR       (PWM_FULL / 2u)
#define KEY_DEBOUNCE_MS    200u    /* 机械抖动窗口，同时保证长按不重复触发 */
#define MODE_BREATH        0u      /* 呼吸灯 */
#define MODE_STEADY        1u      /* 常亮（25/50/75/100% 四档） */
#define MODE_BLINK         2u      /* 闪烁 */
#define MODE_COUNT         3u
#define LEVEL_COUNT        4u
#define CAP_MIN_PERIOD_US  20u     /* 捕获周期下限，滤掉毛刺 */
/* USER CODE END PD */

/* Private macro -------------------------------------------------------------*/
/* USER CODE BEGIN PM */

/* USER CODE END PM */

/* Private variables ---------------------------------------------------------*/

/* USER CODE BEGIN PV */
/* Keil Watch 窗口观察这四个变量（与课件一致） */
volatile uint8_t  mode    = MODE_BREATH;  /* 当前模式 0/1/2 */
volatile uint8_t  level   = 0u;           /* 0..3：呼吸速度 / 亮度档 / 闪烁频率 */
volatile int8_t   step    = 1;            /* 呼吸方向 +1 变亮 / -1 变暗 */
volatile uint32_t app_ms  = 0u;           /* 1 ms 系统节拍 */

volatile uint8_t  paused      = 0u;       /* K3 暂停标志 */
volatile uint16_t duty        = 0u;       /* 当前比较值 0..1000 */
volatile uint32_t loop_cnt    = 0u;       /* 主循环计数，证明主循环未被阻塞 */

volatile uint32_t cap_freq_hz      = 0u;  /* 选做：捕获到的频率 */
volatile uint16_t cap_duty_permille = 0u; /* 选做：捕获到的占空比 ×1000 */
/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
void SystemClock_Config(void);
/* USER CODE BEGIN PFP */
static void     App_SetDuty(uint16_t ccr);
static void     App_ApplyMode(void);
static void     App_Tick1ms(void);
static uint8_t  App_KeyAccept(uint8_t idx);
static void     App_CaptureEdge(void);
/* USER CODE END PFP */

/* Private user code ---------------------------------------------------------*/
/* USER CODE BEGIN 0 */
static uint32_t s_key_last[3]  = {0u, 0u, 0u};
static uint32_t s_blink_ms     = 0u;
static uint16_t s_cap_period   = 0u;

/* 写比较值：LED 低电平点亮，CCR 越大越亮 */
static void App_SetDuty(uint16_t ccr)
{
  duty = ccr;
  __HAL_TIM_SET_COMPARE(&htim10, TIM_CHANNEL_1, ccr);
}

/* 进入某个模式时的状态复位：呼吸从最暗开始，闪烁相位归零 */
static void App_ApplyMode(void)
{
  switch (mode)
  {
    case MODE_BREATH:
      step = 1;
      App_SetDuty(0u);
      break;

    case MODE_STEADY:
      App_SetDuty((uint16_t)(((uint16_t)level + 1u) * (PWM_FULL / LEVEL_COUNT)));
      break;

    default: /* MODE_BLINK */
      s_blink_ms = 0u;
      App_SetDuty(0u);
      break;
  }
}

/* 1 ms 节拍：只做状态推进，不做任何阻塞延时 */
static void App_Tick1ms(void)
{
  uint32_t half_ms;
  int16_t  next;

  if (paused)
  {
    return;
  }

  switch (mode)
  {
    case MODE_BREATH:
      next = (int16_t)duty + (int16_t)(step * (int16_t)(1u << level));
      if (next >= (int16_t)PWM_MAX_CCR)
      {
        next = (int16_t)PWM_MAX_CCR;
        step = -1;
      }
      else if (next <= 0)
      {
        next = 0;
        step = 1;
      }
      App_SetDuty((uint16_t)next);
      break;

    case MODE_STEADY:
      App_SetDuty((uint16_t)(((uint16_t)level + 1u) * (PWM_FULL / LEVEL_COUNT)));
      break;

    default: /* MODE_BLINK：周期 1000>>level ms，占空比固定 50% */
      s_blink_ms++;
      half_ms = (uint32_t)(PWM_FULL / 2u) >> level;
      App_SetDuty(((s_blink_ms % (half_ms * 2u)) < half_ms) ? PWM_HALF_CCR : 0u);
      break;
  }
}

/* 按键去抖：EXTI 已保证一次按下只有一个下降沿，这里再过滤抖动 */
static uint8_t App_KeyAccept(uint8_t idx)
{
  uint32_t now = app_ms;

  if ((uint32_t)(now - s_key_last[idx]) < KEY_DEBOUNCE_MS)
  {
    return 0u;
  }
  s_key_last[idx] = now;
  return 1u;
}

/* 选做：TIM14 双沿捕获，用相邻两次上升沿算周期，再算高电平时间 */
static void App_CaptureEdge(void)
{
  static uint8_t  wait_fall = 0u;
  static uint8_t  have_rise = 0u;
  static uint16_t t_rise    = 0u;
  uint16_t t_now = (uint16_t)HAL_TIM_ReadCapturedValue(&htim14, TIM_CHANNEL_1);
  uint16_t delta;

  if (wait_fall == 0u)                        /* 上升沿 */
  {
    if (have_rise != 0u)
    {
      delta = (uint16_t)(t_now - t_rise);     /* 16 位减法天然处理回绕 */
      if (delta >= CAP_MIN_PERIOD_US)
      {
        s_cap_period = delta;
        cap_freq_hz  = 1000000u / (uint32_t)delta;
      }
    }
    t_rise    = t_now;
    have_rise = 1u;
    wait_fall = 1u;
    TIM14->CCER |= TIM_CCER_CC1P;             /* 改为捕获下降沿 */
  }
  else                                        /* 下降沿 */
  {
    delta = (uint16_t)(t_now - t_rise);
    if (s_cap_period != 0u)
    {
      cap_duty_permille = (uint16_t)(((uint32_t)delta * 1000u) / (uint32_t)s_cap_period);
    }
    wait_fall = 0u;
    TIM14->CCER &= ~TIM_CCER_CC1P;            /* 回到上升沿 */
  }
}
/* USER CODE END 0 */

/**
  * @brief  The application entry point.
  * @retval int
  */
int main(void)
{

  /* USER CODE BEGIN 1 */
  uint32_t hb_ms = 0u;
  /* USER CODE END 1 */

  /* MCU Configuration--------------------------------------------------------*/

  /* Reset of all peripherals, Initializes the Flash interface and the Systick. */
  HAL_Init();

  /* USER CODE BEGIN Init */

  /* USER CODE END Init */

  /* Configure the system clock */
  SystemClock_Config();

  /* USER CODE BEGIN SysInit */

  /* USER CODE END SysInit */

  /* Initialize all configured peripherals */
  MX_GPIO_Init();
  MX_TIM7_Init();
  MX_TIM10_Init();
  MX_TIM14_Init();
  /* USER CODE BEGIN 2 */
  HAL_TIM_PWM_Start(&htim10, TIM_CHANNEL_1);   /* 1 kHz PWM，PF6/LED7 */
  App_ApplyMode();                            /* 呼吸从最暗开始 */
  HAL_TIM_Base_Start_IT(&htim7);              /* 1 ms 应用节拍 */
  HAL_TIM_IC_Start_IT(&htim14, TIM_CHANNEL_1);/* 选做：PA7 输入捕获 */
  /* USER CODE END 2 */

  /* Infinite loop */
  /* USER CODE BEGIN WHILE */
  while (1)
  {
    /* USER CODE END WHILE */

    /* USER CODE BEGIN 3 */
    /* 主循环不阻塞：只做心跳与占用统计，按键/呼吸/捕获全部在中断里完成 */
    loop_cnt++;
    if ((uint32_t)(app_ms - hb_ms) >= 500u)
    {
      hb_ms = app_ms;
      HAL_GPIO_TogglePin(LED1_GPIO_Port, LED1_Pin);  /* LED1 500 ms 翻转一次 */
    }
  }
  /* USER CODE END 3 */
}

/**
  * @brief System Clock Configuration
  * @retval None
  */
void SystemClock_Config(void)
{
  RCC_OscInitTypeDef RCC_OscInitStruct = {0};
  RCC_ClkInitTypeDef RCC_ClkInitStruct = {0};

  /** Configure the main internal regulator output voltage
  */
  __HAL_RCC_PWR_CLK_ENABLE();
  __HAL_PWR_VOLTAGESCALING_CONFIG(PWR_REGULATOR_VOLTAGE_SCALE1);

  /** Initializes the RCC Oscillators according to the specified parameters
  * in the RCC_OscInitTypeDef structure.
  */
  RCC_OscInitStruct.OscillatorType = RCC_OSCILLATORTYPE_HSE;
  RCC_OscInitStruct.HSEState = RCC_HSE_ON;
  RCC_OscInitStruct.PLL.PLLState = RCC_PLL_ON;
  RCC_OscInitStruct.PLL.PLLSource = RCC_PLLSOURCE_HSE;
  RCC_OscInitStruct.PLL.PLLM = 25;
  RCC_OscInitStruct.PLL.PLLN = 336;
  RCC_OscInitStruct.PLL.PLLP = RCC_PLLP_DIV2;
  RCC_OscInitStruct.PLL.PLLQ = 4;
  if (HAL_RCC_OscConfig(&RCC_OscInitStruct) != HAL_OK)
  {
    Error_Handler();
  }

  /** Initializes the CPU, AHB and APB buses clocks
  */
  RCC_ClkInitStruct.ClockType = RCC_CLOCKTYPE_HCLK|RCC_CLOCKTYPE_SYSCLK
                              |RCC_CLOCKTYPE_PCLK1|RCC_CLOCKTYPE_PCLK2;
  RCC_ClkInitStruct.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
  RCC_ClkInitStruct.AHBCLKDivider = RCC_SYSCLK_DIV1;
  RCC_ClkInitStruct.APB1CLKDivider = RCC_HCLK_DIV4;
  RCC_ClkInitStruct.APB2CLKDivider = RCC_HCLK_DIV2;

  if (HAL_RCC_ClockConfig(&RCC_ClkInitStruct, FLASH_LATENCY_5) != HAL_OK)
  {
    Error_Handler();
  }
}

/* USER CODE BEGIN 4 */
/* TIM7：1 ms 应用节拍，驱动呼吸/闪烁状态机 */
void HAL_TIM_PeriodElapsedCallback(TIM_HandleTypeDef *htim)
{
  if (htim->Instance == TIM7)
  {
    app_ms++;
    App_Tick1ms();
  }
}

/* TIM14：输入捕获回调 */
void HAL_TIM_IC_CaptureCallback(TIM_HandleTypeDef *htim)
{
  if ((htim->Instance == TIM14) && (htim->Channel == HAL_TIM_ACTIVE_CHANNEL_1))
  {
    App_CaptureEdge();
  }
}

/* 三个按键共用 EXTI 回调，均为下降沿触发：按住期间不会产生第二个沿 */
void HAL_GPIO_EXTI_Callback(uint16_t GPIO_Pin)
{
  switch (GPIO_Pin)
  {
    case K1_Pin:                                  /* K1/PE0：切换模式 */
      if (App_KeyAccept(0u) != 0u)
      {
        mode = (uint8_t)((mode + 1u) % MODE_COUNT);
        paused = 0u;                              /* 切模式时自动退出暂停 */
        App_ApplyMode();
      }
      break;

    case K2_Pin:                                  /* K2/PE1：调速 / 调亮度 / 调闪频 */
      if (App_KeyAccept(1u) != 0u)
      {
        level = (uint8_t)((level + 1u) % LEVEL_COUNT);
      }
      break;

    case K3_Pin:                                  /* K3/PE2：暂停 / 继续 */
      if (App_KeyAccept(2u) != 0u)
      {
        paused = (uint8_t)(paused == 0u);
      }
      break;

    default:
      break;
  }
}
/* USER CODE END 4 */

/**
  * @brief  This function is executed in case of error occurrence.
  * @retval None
  */
void Error_Handler(void)
{
  /* USER CODE BEGIN Error_Handler_Debug */
  /* User can add his own implementation to report the HAL error return state */
  __disable_irq();
  while (1)
  {
  }
  /* USER CODE END Error_Handler_Debug */
}
#ifdef USE_FULL_ASSERT
/**
  * @brief  Reports the name of the source file and the source line number
  *         where the assert_param error has occurred.
  * @param  file: pointer to the source file name
  * @param  line: assert_param error line source number
  * @retval None
  */
void assert_failed(uint8_t *file, uint32_t line)
{
  /* USER CODE BEGIN 6 */
  /* User can add his own implementation to report the file name and line number,
     ex: printf("Wrong parameters value: file %s on line %d\r\n", file, line) */
  /* USER CODE END 6 */
}
#endif /* USE_FULL_ASSERT */
