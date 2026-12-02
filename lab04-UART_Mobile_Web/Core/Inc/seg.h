#ifndef SEG_H
#define SEG_H

#include <stdint.h>

void SEG_Init(void);
void SEG_ShowTime(uint8_t hour, uint8_t minute, uint8_t second);
void SEG_ScanISR(void);

#endif
