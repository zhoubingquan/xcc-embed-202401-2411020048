# xcc-embed-202401-2411020048
> 嵌入式系统课程作业仓库

## 个人信息
- 姓名：周炳权
- 班级：2024级 计算与智能学院
- 学号：2411020048

## 仓库说明
本仓库用于存放嵌入式系统课程全部实验代码，所有实验统一存放在此公开仓库，不新建多个独立仓库。
使用 GitHub Desktop 完成本地 commit + push，保留完整开发提交记录，不使用网页拖拽上传。

## 仓库目录
xcc-embed-202401-2411020048
├── README.md
├── .gitignore
├── lab01-led        # 实验1：LED流水灯
├── lab02-keyboard   # 实验2：矩阵键盘寄存器扫描与键值显示
├── lab03-PWM_BreathingLED   # 实验3：PWM调光与按键控制呼吸灯
├── lab04-UART_Mobile_Web   # 实验4：串口上报与手机网页检测

## .gitignore 功能说明
过滤Keil、STM32CubeMX编译临时文件、axf、hex以及庞大的HAL驱动库Drivers文件夹，只保留核心工程源码。

## 实验记录
### lab01-led
实验名称：STM32 LED流水灯
功能：实现LED循环流水点亮
开发平台：STM32F407 + STM32CubeMX + Keil5
### lab02-keyboard
实验名称：STM32 4×4矩阵键盘
功能：矩阵按键扫描，按键检测
开发平台：STM32F407 + STM32CubeMX + Keil5
### lab03-PWM_BreathingLED
实验名称：PWM调光与按键控制呼吸灯
功能：利用定时器生成PWM信号实现LED亮度渐变呼吸效果，支持按键切换模式、调节PWM占空比
开发平台：STM32F407 + STM32CubeMX + Keil5
### lab04-UART_Mobile_Web
实验名称：串口上报与手机网页检测
功能：配置USART串口，单片机向上位机发送采集数据；配合手机网页端完成数据接收、状态检测与简单交互
开发平台：STM32F407 + STM32CubeMX + Keil5

## 使用说明
克隆仓库后，进入对应实验文件夹，使用
STM32CubeMX打开.joc工程文件，按需重新生成代码：
使用Keil5打开工程，编译后下载程序到STM32F407开发板即可运行。

> ⚠️ 备注：本工程省略Drivers HAL库，下载工程后使用STM32CubeMX重新生成代码即可编译运行。
