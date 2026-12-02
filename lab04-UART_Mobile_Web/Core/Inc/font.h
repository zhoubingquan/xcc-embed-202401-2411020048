#ifndef FONT_H
#define FONT_H
#include <stdint.h>

#define FONT_FIRST 0x20
#define FONT_LAST  0x7E

extern const uint8_t font8x16[FONT_LAST - FONT_FIRST + 1][16];
extern const uint8_t font16x32[FONT_LAST - FONT_FIRST + 1][64];

#endif
