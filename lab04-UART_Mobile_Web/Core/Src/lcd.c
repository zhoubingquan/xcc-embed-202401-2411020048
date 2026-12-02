#include "lcd.h"
#include "font.h"
#include "main.h"

#define LCD_CMD (*(volatile uint16_t *)0x6C00007Eu)
#define LCD_DAT (*(volatile uint16_t *)0x6C000080u)

static void wr_cmd(uint8_t c)
{
  LCD_CMD = (uint16_t)c;
}

static void wr_dat(uint16_t d)
{
  LCD_DAT = d;
}

static void win(uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1)
{
  wr_cmd(0x2A);
  wr_dat((uint16_t)(x0 >> 8)); wr_dat((uint16_t)(x0 & 0xFFu));
  wr_dat((uint16_t)(x1 >> 8)); wr_dat((uint16_t)(x1 & 0xFFu));
  wr_cmd(0x2B);
  wr_dat((uint16_t)(y0 >> 8)); wr_dat((uint16_t)(y0 & 0xFFu));
  wr_dat((uint16_t)(y1 >> 8)); wr_dat((uint16_t)(y1 & 0xFFu));
  wr_cmd(0x2C);
}

typedef struct
{
  uint8_t reg;
  uint8_t len;
  const uint8_t *val;
} init_seq_t;

static const uint8_t p_CF[3] = {0x00, 0xC1, 0x30};
static const uint8_t p_ED[4] = {0x64, 0x03, 0x12, 0x81};
static const uint8_t p_E8[3] = {0x85, 0x10, 0x7A};
static const uint8_t p_CB[5] = {0x39, 0x2C, 0x00, 0x34, 0x02};
static const uint8_t p_F7[1] = {0x20};
static const uint8_t p_EA[2] = {0x00, 0x00};
static const uint8_t p_C0[1] = {0x1B};
static const uint8_t p_C1[1] = {0x01};
static const uint8_t p_C5[2] = {0x30, 0x30};
static const uint8_t p_C7[1] = {0xB7};
static const uint8_t p_36[1] = {0x68}; /* MY+MX+MV+BGR: 横屏 320x240 */
static const uint8_t p_3A[1] = {0x55}; /* RGB565 */
static const uint8_t p_B1[2] = {0x00, 0x1A};
static const uint8_t p_B6[2] = {0x0A, 0xA2};
static const uint8_t p_F2[1] = {0x00};
static const uint8_t p_26[1] = {0x01};
static const uint8_t p_E0[15] = {0x0F, 0x2A, 0x28, 0x08, 0x0E, 0x08, 0x54, 0xA9,
                                 0x43, 0x0A, 0x0F, 0x00, 0x00, 0x00, 0x00};
static const uint8_t p_E1[15] = {0x00, 0x15, 0x17, 0x07, 0x11, 0x06, 0x2B, 0x56,
                                 0x3C, 0x05, 0x10, 0x0F, 0x3F, 0x3F, 0x0F};

static const init_seq_t seq[] = {
    {0xCF, 3, p_CF}, {0xED, 4, p_ED}, {0xE8, 3, p_E8}, {0xCB, 5, p_CB},
    {0xF7, 1, p_F7}, {0xEA, 2, p_EA}, {0xC0, 1, p_C0}, {0xC1, 1, p_C1},
    {0xC5, 2, p_C5}, {0xC7, 1, p_C7}, {0x36, 1, p_36}, {0x3A, 1, p_3A},
    {0xB1, 2, p_B1}, {0xB6, 2, p_B6}, {0xF2, 1, p_F2}, {0x26, 1, p_26},
    {0xE0, 15, p_E0}, {0xE1, 15, p_E1}};

void LCD_Init(void)
{
  uint32_t i;
  uint8_t j;

  HAL_Delay(50);
  for (i = 0; i < sizeof(seq) / sizeof(seq[0]); i++)
  {
    wr_cmd(seq[i].reg);
    for (j = 0; j < seq[i].len; j++)
    {
      wr_dat(seq[i].val[j]);
    }
  }
  wr_cmd(0x11); /* Sleep Out */
  HAL_Delay(120);
  wr_cmd(0x29); /* Display ON */
}

void LCD_Fill(uint16_t color)
{
  uint32_t n;
  win(0, 0, LCD_W - 1, LCD_H - 1);
  for (n = 0; n < (uint32_t)LCD_W * LCD_H; n++)
  {
    wr_dat(color);
  }
}

void LCD_FillRect(uint16_t x, uint16_t y, uint16_t w, uint16_t h, uint16_t color)
{
  uint32_t n;
  if (w == 0 || h == 0 || x >= LCD_W || y >= LCD_H)
  {
    return;
  }
  if ((uint32_t)x + w > LCD_W) { w = (uint16_t)(LCD_W - x); }
  if ((uint32_t)y + h > LCD_H) { h = (uint16_t)(LCD_H - y); }
  win(x, y, (uint16_t)(x + w - 1), (uint16_t)(y + h - 1));
  for (n = 0; n < (uint32_t)w * h; n++)
  {
    wr_dat(color);
  }
}

void LCD_HLine(uint16_t x, uint16_t y, uint16_t w, uint16_t color)
{
  LCD_FillRect(x, y, w, 1, color);
}

/* 8x16：每个字形 16 行，每行 1 字节，bit7 在最左 */
static void glyph8(uint16_t x, uint16_t y, char ch, uint16_t fg, uint16_t bg)
{
  const uint8_t *g;
  uint8_t row, bits;

  if ((uint8_t)ch < FONT_FIRST || (uint8_t)ch > FONT_LAST)
  {
    ch = '?';
  }
  g = font8x16[(uint8_t)ch - FONT_FIRST];
  win(x, y, (uint16_t)(x + 7), (uint16_t)(y + 15));
  for (row = 0; row < 16; row++)
  {
    bits = g[row];
    for (uint8_t col = 0; col < 8; col++)
    {
      wr_dat((bits & (0x80u >> col)) ? fg : bg);
    }
  }
}

/* 16x32：每个字形 32 行，每行 2 字节，高字节在左 */
static void glyph16(uint16_t x, uint16_t y, char ch, uint16_t fg, uint16_t bg)
{
  const uint8_t *g;
  uint8_t row;

  if ((uint8_t)ch < FONT_FIRST || (uint8_t)ch > FONT_LAST)
  {
    ch = '?';
  }
  g = font16x32[(uint8_t)ch - FONT_FIRST];
  win(x, y, (uint16_t)(x + 15), (uint16_t)(y + 31));
  for (row = 0; row < 32; row++)
  {
    uint16_t bits = (uint16_t)(((uint16_t)g[row * 2] << 8) | g[row * 2 + 1]);
    for (uint8_t col = 0; col < 16; col++)
    {
      wr_dat((bits & (0x8000u >> col)) ? fg : bg);
    }
  }
}

void LCD_Text8(uint16_t x, uint16_t y, const char *s, uint16_t fg, uint16_t bg)
{
  while (*s != '\0')
  {
    glyph8(x, y, *s, fg, bg);
    x = (uint16_t)(x + 8);
    s++;
  }
}

void LCD_Text16(uint16_t x, uint16_t y, const char *s, uint16_t fg, uint16_t bg)
{
  while (*s != '\0')
  {
    glyph16(x, y, *s, fg, bg);
    x = (uint16_t)(x + 16);
    s++;
  }
}

static uint16_t str_len(const char *s)
{
  uint16_t n = 0;
  while (s[n] != '\0')
  {
    n++;
  }
  return n;
}

void LCD_Text8Center(uint16_t y, const char *s, uint16_t fg, uint16_t bg)
{
  uint16_t w = (uint16_t)(str_len(s) * 8);
  uint16_t x = (w < LCD_W) ? (uint16_t)((LCD_W - w) / 2) : 0;
  LCD_Text8(x, y, s, fg, bg);
}

void LCD_Text16Center(uint16_t y, const char *s, uint16_t fg, uint16_t bg)
{
  uint16_t w = (uint16_t)(str_len(s) * 16);
  uint16_t x = (w < LCD_W) ? (uint16_t)((LCD_W - w) / 2) : 0;
  LCD_Text16(x, y, s, fg, bg);
}
