#ifndef LCD_DRIVER_H
#define LCD_DRIVER_H

#include <stdint.h>

/* ILI9341 320x240 横屏，FSMC Bank1 NE4
 * 命令口 0x6C00007E (A6=0)，数据口 0x6C000080 (A6=1) */
#define LCD_W 320
#define LCD_H 240

#define C_BLACK  0x0000u
#define C_WHITE  0xFFFFu
#define C_RED    0xF800u
#define C_GREEN  0x07E0u
#define C_BLUE   0x001Fu
#define C_CYAN   0x07FFu
#define C_YELLOW 0xFFE0u
#define C_ORANGE 0xFD20u
#define C_GRAY   0x8410u
#define C_NAVY   0x0841u

void LCD_Init(void);
void LCD_Fill(uint16_t color);
void LCD_FillRect(uint16_t x, uint16_t y, uint16_t w, uint16_t h, uint16_t color);
void LCD_HLine(uint16_t x, uint16_t y, uint16_t w, uint16_t color);

void LCD_Text8(uint16_t x, uint16_t y, const char *s, uint16_t fg, uint16_t bg);
void LCD_Text16(uint16_t x, uint16_t y, const char *s, uint16_t fg, uint16_t bg);
void LCD_Text8Center(uint16_t y, const char *s, uint16_t fg, uint16_t bg);
void LCD_Text16Center(uint16_t y, const char *s, uint16_t fg, uint16_t bg);

#endif
