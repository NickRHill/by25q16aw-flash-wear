// flash_read: read-only check of the two worn sectors left by flash_wear (1FE000-1FFFFF).
//
// Loaded straight into RAM; it contains no write, erase or write-enable command, so it cannot change
// the flash. Only runs on the board whose flash unique ID is BOARD_ID_HEX (cmake -DBOARD_ID=...).
// USB serial command READ prints, for each of the 32 pages and each of three SPI clock dividers, the
// AND and the OR of 500 reads (bits that were ever 0 and ever 1), then the chip temperature. The host
// compares these with the expected patterns (host/retention.py).
#include <stdio.h>
#include <string.h>
#include "pico/stdlib.h"
#include "pico/bootrom.h"
#include "hardware/adc.h"
#include "hardware/sync.h"
#include "hardware/structs/ssi.h"
#include "hardware/structs/io_qspi.h"

#define PAGE 256u
#define BASE 0x1FE000u
#ifndef BOARD_ID_HEX
#error "set BOARD_ID: cmake -DBOARD_ID=<flash id of the board, 16 hex digits>"
#endif
static bool board_ok(const uint8_t *uid) {          // uid: bytes 4-11 of the 4Bh reply, as picotool shows them
    const char *h = BOARD_ID_HEX;
    for (int i = 0; i < 8; i++) {
        unsigned v;
        if (sscanf(h + 2 * i, "%2x", &v) != 1 || v != uid[i]) return false;
    }
    return true;
}
static const uint32_t DIV[3] = {4, 16, 64};        // 31, 7.8 and 2 MHz; 16 is what flash_wear used

static void cs(bool high) {
    hw_write_masked(&io_qspi_hw->io[1].ctrl,
        (high ? IO_QSPI_GPIO_QSPI_SS_CTRL_OUTOVER_VALUE_HIGH : IO_QSPI_GPIO_QSPI_SS_CTRL_OUTOVER_VALUE_LOW)
            << IO_QSPI_GPIO_QSPI_SS_CTRL_OUTOVER_LSB,
        IO_QSPI_GPIO_QSPI_SS_CTRL_OUTOVER_BITS);
}
static void xfer(const uint8_t *tx, uint8_t *rx, size_t n) {
    size_t txr = n, rxr = n;
    while (txr || rxr) {
        uint32_t f = ssi_hw->sr;
        if ((f & SSI_SR_TFNF_BITS) && txr && rxr - txr < 14) { ssi_hw->dr0 = tx ? *tx++ : 0; --txr; }
        if ((f & SSI_SR_RFNE_BITS) && rxr) { uint8_t b = (uint8_t)ssi_hw->dr0; if (rx) *rx++ = b; --rxr; }
    }
}
static void spi_div(uint32_t d) { ssi_hw->ssienr = 0; ssi_hw->baudr = d; ssi_hw->ssienr = 1; }
static void rd(uint32_t a, uint8_t *d, size_t n) {   // 03h, the plain read command
    const uint8_t h[4] = {0x03, (uint8_t)(a >> 16), (uint8_t)(a >> 8), (uint8_t)a};
    cs(0); xfer(h, NULL, 4); xfer(NULL, d, n); cs(1);
}
static void hex(const uint8_t *d) { for (uint32_t i = 0; i < PAGE; i++) printf("%02x", d[i]); }

int main(void) {
    stdio_init_all();
    adc_init(); adc_set_temp_sensor_enabled(true);
    rom_connect_internal_flash_fn connect = (rom_connect_internal_flash_fn)rom_func_lookup(ROM_FUNC_CONNECT_INTERNAL_FLASH);
    rom_flash_exit_xip_fn exit_xip = (rom_flash_exit_xip_fn)rom_func_lookup(ROM_FUNC_FLASH_EXIT_XIP);
    uint32_t s = save_and_disable_interrupts();
    connect(); exit_xip();
    restore_interrupts(s);
    char line[16]; unsigned n = 0;
    for (;;) {
        int c = getchar_timeout_us(100000);
        if (c == PICO_ERROR_TIMEOUT) continue;
        if (c != '\r' && c != '\n') { if (n < sizeof line - 1) line[n++] = (char)c; continue; }
        line[n] = 0; n = 0;
        if (strcmp(line, "READ")) { if (*line) printf("commands: READ\nEND\n"); continue; }
        const uint8_t j = 0x9F, u = 0x4B;
        uint8_t id[3], uid[12];
        spi_div(16);
        cs(0); xfer(&j, NULL, 1); xfer(NULL, id, 3); cs(1);
        cs(0); xfer(&u, NULL, 1); xfer(NULL, uid, 12); cs(1);
        printf("ID %02x%02x%02x ", id[0], id[1], id[2]);
        for (int i = 4; i < 12; i++) printf("%02X", uid[i]);
        printf("\n");
        if (!board_ok(uid + 4)) { printf("not the board this is for\nEND\n"); continue; }
        static uint8_t a[PAGE], o[PAGE], b[PAGE];
        for (uint32_t p = 0; p < 32; p++)
            for (int k = 0; k < 3; k++) {
                spi_div(DIV[k]);
                memset(a, 0xFF, PAGE); memset(o, 0, PAGE);
                for (int r = 0; r < 500; r++) {
                    rd(BASE + p * PAGE, b, PAGE);
                    for (uint32_t i = 0; i < PAGE; i++) { a[i] &= b[i]; o[i] |= b[i]; }
                }
                printf("P %lu %lu ", (unsigned long)p, (unsigned long)DIV[k]); hex(a); printf(" "); hex(o); printf("\n");
            }
        spi_div(16);
        adc_select_input(4);
        uint32_t t = 0;
        for (int i = 0; i < 64; i++) t += adc_read();
        printf("T %lu\nEND\n", (unsigned long)((t + 32) / 64));
    }
}
