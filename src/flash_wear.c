// flash_wear: endurance test for the BYTe BY25Q16AW flash chip on one sacrificial RP2040 board.
//
// WEARS OUT the last two 4 KB sectors. It only runs on the board whose flash unique ID is BOARD_ID_HEX
// (set with cmake -DBOARD_ID=...; picotool info shows it as "flash id").
// The image is copied from flash to RAM at power-up and never reads flash for itself again.
//
// LED: slow on/off = waiting 10 s before starting; N short blinks every 10 s = N fifths of the work
// left (5 to 1); rapid flashing = fault, nothing more is written; steady on = finished, results
// checked, safe to disconnect. When finished it erases its own loader, so it can never run again and
// the board powers up in BOOTSEL mode; read the results with picotool (host/decode.py).
// After a power cut or reset it resumes from the last save (every 5 minutes and after every check).
// USB serial: STATUS, HOLD (save and pause), RUN. Miniature build only: SWEEP (erase speeds), BREAK
// (corrupt two bits of one page, which must then be reported) and RESET (restart in mid-operation).
//
// 32 test pages ("slots"), by role:
//   control  4  never cycled
//   conv     8  page erase 81h, then write the whole page; pairs at 1k, 10k, 100k, 1M cycles
//   append   8  write 2 bytes, no erase command; same levels
//   log      4  128 records of 2 bytes, then 81h; 10,000 fills; two pages are filled backwards
//   rest     4  2 conv, 2 append, 10k cycles, 2 s apart
//   spare    4
// The first page of each pair is measured (check()); the second is a "keep" page, which at the end
// gets a known pattern and from then on is only read.
#include <stdio.h>
#include <string.h>
#include "pico/stdlib.h"
#include "pico/bootrom.h"
#include "hardware/adc.h"
#include "hardware/sync.h"
#include "hardware/timer.h"
#include "hardware/watchdog.h"
#include "hardware/structs/ssi.h"
#include "hardware/structs/io_qspi.h"

#define PAGE 256u
#define SECTOR 4096u
#ifndef BOARD_ID_HEX
#error "set BOARD_ID: cmake -DBOARD_ID=<flash id of the board to wear out, 16 hex digits>"
#endif
#define LOADER_END 0x040000u                       // firmware lives below this
#define RES 0x080000u                              // results area: 1 MB, 4096 pages, each written once
#define RES_END 0x180000u
#ifdef MINI                                        // every count divided by 1000, on scrap sectors
#define RUN_TAG 0x494E494Du                        // "MINI"
#define TEST 0x1E0000u
#define UNIT 1u
#define FILLS 10u
#define RESTED 10u
#define SAVE_MS 10000u
#else
#define RUN_TAG 0x4C4C5546u                        // "FULL"
#define TEST 0x1FE000u
#define UNIT 1000u
#define FILLS 10000u
#define RESTED 10000u
#define SAVE_MS 300000u
#endif
#define TOP (1000u * UNIT)
#define NS 32u

// ---- SPI. Everything runs from RAM, so the flash stays out of XIP mode for good.
static void cs(bool high) {
    hw_write_masked(&io_qspi_hw->io[1].ctrl,
        (high ? IO_QSPI_GPIO_QSPI_SS_CTRL_OUTOVER_VALUE_HIGH : IO_QSPI_GPIO_QSPI_SS_CTRL_OUTOVER_VALUE_LOW)
            << IO_QSPI_GPIO_QSPI_SS_CTRL_OUTOVER_LSB,
        IO_QSPI_GPIO_QSPI_SS_CTRL_OUTOVER_BITS);
}
// At most 14 bytes are in flight, so the 16-byte receive FIFO cannot overflow even if interrupted.
static void xfer(const uint8_t *tx, uint8_t *rx, size_t n) {
    size_t txr = n, rxr = n;
    while (txr || rxr) {
        uint32_t f = ssi_hw->sr;
        if ((f & SSI_SR_TFNF_BITS) && txr && rxr - txr < 14) { ssi_hw->dr0 = tx ? *tx++ : 0; --txr; }
        if ((f & SSI_SR_RFNE_BITS) && rxr) { uint8_t b = (uint8_t)ssi_hw->dr0; if (rx) *rx++ = b; --rxr; }
    }
}
static uint32_t spi_div(uint32_t d) {
    uint32_t old = ssi_hw->baudr;
    ssi_hw->ssienr = 0; ssi_hw->baudr = d; ssi_hw->ssienr = 1;
    return old;
}
static void spi_start(void) {
    rom_connect_internal_flash_fn connect = (rom_connect_internal_flash_fn)rom_func_lookup(ROM_FUNC_CONNECT_INTERNAL_FLASH);
    rom_flash_exit_xip_fn exit_xip = (rom_flash_exit_xip_fn)rom_func_lookup(ROM_FUNC_FLASH_EXIT_XIP);
    uint32_t s = save_and_disable_interrupts();
    connect(); exit_xip();
    restore_interrupts(s);
}
static void op1(uint8_t c) { cs(0); xfer(&c, NULL, 1); cs(1); }
static void head(uint8_t c, uint32_t a) {
    const uint8_t h[4] = {c, (uint8_t)(a >> 16), (uint8_t)(a >> 8), (uint8_t)a};
    xfer(h, NULL, 4);
}
static uint8_t status(void) { uint8_t c = 0x05, v; cs(0); xfer(&c, NULL, 1); xfer(NULL, &v, 1); cs(1); return v; }
static void rd(uint32_t a, uint8_t *d, size_t n) { cs(0); head(0x03, a); xfer(NULL, d, n); cs(1); }

static void tick(void);
static void fault(const char *why);
static bool writable(uint32_t a) {
    return (a >= RES && a < RES_END) || (a >= TEST && a < TEST + 2 * SECTOR);
}
static uint32_t busy_min = ~0u, busy_max, ers_min = ~0u, ers_max;   // us, test pages, since the last save
static uint32_t wait_idle(void) {
    uint32_t t0 = timer_hw->timerawl, dt;
    while (status() & 1) if (timer_hw->timerawl - t0 > 2000000) fault("chip stayed busy");
    dt = timer_hw->timerawl - t0;
    return dt;
}
static void wr(uint32_t a, const uint8_t *d, size_t n) {
    if (!writable(a)) fault("write address");
    op1(0x06);
    cs(0); head(0x02, a); xfer(d, NULL, n); cs(1);
    uint32_t t = wait_idle();
    if (a >= TEST) { if (t < busy_min) busy_min = t; if (t > busy_max) busy_max = t; }
}
static void er(uint8_t opcode, uint32_t a) {       // 81h page, 20h sector
    if (!writable(a)) fault("erase address");
    op1(0x06);
    cs(0); head(opcode, a); cs(1);
    uint32_t t = wait_idle();
    if (a >= TEST) { if (t < ers_min) ers_min = t; if (t > ers_max) ers_max = t; }
}
// Start a command and cut it with a software reset us microseconds after CS rises.
static void cut(uint8_t opcode, uint32_t a, const uint8_t *d, size_t n, uint32_t us) {
    if (!writable(a)) fault("cut address");
    op1(0x06);
    uint32_t s = save_and_disable_interrupts();
    cs(0); head(opcode, a); if (n) xfer(d, NULL, n); cs(1);
    uint32_t t0 = timer_hw->timerawl;
    while (timer_hw->timerawl - t0 < us) tight_loop_contents();
    op1(0x66); op1(0x99);
    restore_interrupts(s);
    busy_wait_us_32(600);                          // reset recovery, 300 us in the datasheet
    wait_idle();
}

static bool board_ok(const uint8_t *uid) {          // uid: bytes 4-11 of the 4Bh reply, as picotool shows them
    const char *h = BOARD_ID_HEX;
    for (int i = 0; i < 8; i++) {
        unsigned v;
        if (sscanf(h + 2 * i, "%2x", &v) != 1 || v != uid[i]) return false;
    }
    return true;
}

// ---- Patterns. All are formulas of position and cycle, so the host can recompute every bit's history.
static uint32_t hash(uint32_t x) { x ^= x >> 16; x *= 0x7FEB352Du; x ^= x >> 15; x *= 0x846CA68Bu; x ^= x >> 16; return x; }

// Fixed balanced pattern for conv, append and rest pages: in every byte four bits are 0 and four are 1.
// The second page of a pair gets the complement, so every position sees both kinds.
static const uint8_t four[8] = {0x0F, 0x33, 0x55, 0x69, 0x96, 0xAA, 0xCC, 0xF0};
static void fixed_pattern(uint32_t role, uint8_t *d) {
    for (uint32_t i = 0; i < PAGE; i++) d[i] = four[hash(i + 1000 * (role >> 1)) & 7] ^ (role & 1 ? 0xFF : 0);
}
static void keep_pattern(uint32_t slot, uint8_t *d) {   // independent of the stress pattern
    for (uint32_t i = 0; i < PAGE; i++) d[i] = four[hash(i + 1000 * slot + 500000) & 7];
}
// Log record k of fill f on log page q: bit b is 0 in exactly LV[..] of every 8 fills, at scattered fills.
static const uint8_t LV[16] = {0, 8, 1, 7, 2, 6, 3, 5, 5, 3, 6, 2, 7, 1, 8, 0};
static void record(uint32_t q, uint32_t f, uint32_t k, uint8_t *two) {
    uint32_t v = 0;
    for (uint32_t b = 0; b < 16; b++) {
        uint32_t h = hash(b + 16 * k + 2048 * q + 900000);
        bool zero = ((f * ((h & 6) | 1) + (h >> 8)) & 7) < LV[(b + k + 5 * q) & 15];
        if (!zero) v |= 1u << b;
    }
    two[0] = (uint8_t)v; two[1] = (uint8_t)(v >> 8);
}

// ---- Roles
enum { CONTROL, CONV, APPEND, LOG, RCONV, RAPPEND, SPARE };
static uint32_t slot_of(uint32_t role) { return (role * 13 + 5) & 31; }   // spread through both sectors
static uint32_t kind(uint32_t r) {
    return r < 4 ? CONTROL : r < 12 ? CONV : r < 20 ? APPEND : r < 24 ? LOG : r < 26 ? RCONV : r < 28 ? RAPPEND : SPARE;
}
static const uint32_t level[4] = {1 * UNIT, 10 * UNIT, 100 * UNIT, 1000 * UNIT};
static uint32_t goal(uint32_t r) {
    switch (kind(r)) {
        case CONV: return level[(r - 4) >> 1];
        case APPEND: return level[(r - 12) >> 1];
        case LOG: return FILLS;
        case RCONV: case RAPPEND: return RESTED;
        default: return 0;
    }
}
static const uint32_t ladder_steps[] = {0, 1 * UNIT, 3 * UNIT, 10 * UNIT, 30 * UNIT, 100 * UNIT, 300 * UNIT, 1000 * UNIT};
static const uint32_t log_steps[] = {0, FILLS / 10000 * 10, FILLS / 100, FILLS / 10, FILLS / 10 * 3, FILLS};
#define NSTEP(a) (sizeof a / sizeof a[0])

// ---- State, saved with every progress record (256 bytes)
typedef struct {
    uint32_t cnt[NS];                              // cycles (log pages: completed fills), by role
    uint8_t chk[NS];                               // checks done, by role
    uint16_t errs[NS];                             // wrong bits seen, by role (stops at 65535)
    uint32_t round, log_app, busy_min, busy_max, ers_min, ers_max;
    uint16_t resumes, events, evpages, pad;
} state_t;
_Static_assert(sizeof(state_t) == PAGE, "state fits one page");
static state_t st;
static uint8_t expct[NS][PAGE], known[NS][PAGE];   // what each page should hold; errors already reported
static uint32_t logk[4];                           // next record in each log page

// ---- Results: records of n data pages followed by one trailer page, each page written once
enum { R_START = 1, R_PROGRESS, R_CHECK, R_EVENTS, R_RESUME, R_KEEP, R_DONE };
typedef struct {
    uint32_t magic, run, seq, t_s, round;
    uint8_t type, nimg; uint16_t temp, vsys, role, slot, info;
    uint8_t pay[PAGE - 20 - 12 - 8];
    uint32_t data_crc, crc;
} trailer_t;
_Static_assert(sizeof(trailer_t) == PAGE, "trailer fits one page");
#define MAGIC 0x31525746u                          // "FWR1"
static uint32_t rptr = RES, seq;
static uint64_t t_before;                          // seconds run before the last reset

static uint32_t crc32(uint32_t c, const uint8_t *d, size_t n) {
    c = ~c;
    while (n--) { c ^= *d++; for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & -(c & 1)); }
    return ~c;
}
static uint32_t run_s(void) { return (uint32_t)(t_before + time_us_64() / 1000000); }
static uint16_t adc_avg(uint32_t ch) {
    adc_select_input(ch);
    uint32_t s = 0;
    (void)adc_read();
    for (int i = 0; i < 16; i++) s += adc_read();
    return (uint16_t)((s + 8) >> 4);
}

static trailer_t tl;
static void res_begin(uint8_t type) {
    memset(&tl, 0, sizeof tl);
    tl.magic = MAGIC; tl.run = RUN_TAG; tl.type = type;
}
static void res_page(const void *d) {              // write one page and read it back
    uint8_t b[PAGE];
    if (rptr >= RES_END) fault("results area full");
    wr(rptr, d, PAGE);
    rd(rptr, b, PAGE);
    if (memcmp(b, d, PAGE)) { er(0x81, rptr); wr(rptr, d, PAGE); rd(rptr, b, PAGE); }
    if (memcmp(b, d, PAGE)) fault("results page did not verify");
    rptr += PAGE;
}
static void res_image(const void *d) { res_page(d); tl.data_crc = crc32(tl.data_crc, d, PAGE); tl.nimg++; }
static void res_end(void) {
    tl.seq = seq++; tl.t_s = run_s(); tl.round = st.round;
    tl.temp = adc_avg(4); tl.vsys = adc_avg(3);
    tl.crc = crc32(0, (const uint8_t *)&tl, PAGE - 4);
    res_page(&tl);
}

// ---- Errors. A wrong bit is reported once and then left alone, to see what the chip does with it.
enum { E_ERASE0 = 1, E_LOST0, E_LOST1, E_HEALED, E_REERASE_OK, E_REERASE_BAD };
typedef struct { uint32_t cnt; uint16_t bit; uint8_t role, what, k, age, rereads, sent; uint32_t t_s; } event_t;
static event_t ev[16];
static uint32_t nev;
static void ev_flush(void) {
    if (!nev || st.evpages >= 600) { nev = 0; return; }
    res_begin(R_EVENTS);
    uint8_t b[PAGE];
    memset(b, 0xFF, sizeof b); memcpy(b, ev, nev * sizeof ev[0]);
    tl.info = (uint16_t)nev;
    nev = 0; st.evpages++;
    res_image(b); res_end();
}
static uint16_t evs[NS];
static void event(uint32_t r, uint32_t bit, uint8_t what, uint8_t k, uint8_t age, uint8_t rereads, bool sent) {
    if (what <= E_LOST1 && st.errs[r] < 65535) st.errs[r]++;
    if (evs[r] >= 400) return;                     // a failed page must not fill the results area
    evs[r]++; st.events++;
    ev[nev++] = (event_t){st.cnt[r], (uint16_t)bit, (uint8_t)r, what, k, age, rereads, sent, run_s()};
    if (nev == 16) ev_flush();
}
static uint32_t at(uint32_t r) { return TEST + slot_of(r) * PAGE; }

// Compare a page with what it should hold. k: log record just written (or 0xFF); s0, s1: byte range sent.
static void verify(uint32_t r, uint8_t k, uint32_t s0, uint32_t s1) {
    uint8_t g[PAGE];
    rd(at(r), g, PAGE);
    bool same = true;
    for (uint32_t i = 0; i < PAGE; i++) if (g[i] != (expct[r][i] ^ known[r][i])) { same = false; break; }
    if (same) return;
    uint8_t g2[3][PAGE];
    for (int j = 0; j < 3; j++) rd(at(r), g2[j], PAGE);
    for (uint32_t i = 0; i < PAGE; i++) {
        uint8_t diff = g[i] ^ expct[r][i], changed = diff ^ known[r][i];
        for (uint32_t b = 0; changed && b < 8; b++) {
            uint8_t m = (uint8_t)(1u << b);
            if (!(changed & m)) continue;
            uint8_t wrong = 0;                     // of 3 re-reads: 0 = fleeting misread, 3 = really stored
            for (int j = 0; j < 3; j++) wrong += ((g2[j][i] ^ expct[r][i]) & m) != 0;
            uint32_t rec = kind(r) == LOG ? (r >= 22 ? 127 - i / 2 : i / 2) : 0;
            uint8_t age = kind(r) == LOG && k != 0xFF && k >= rec ? (uint8_t)(k - rec) : 0xFF;
            if (diff & m) {
                event(r, i * 8 + b, (expct[r][i] & m) ? E_LOST1 : E_LOST0, k, age, wrong, i >= s0 && i < s1);
                if (wrong >= 2) known[r][i] |= m;
            } else {
                event(r, i * 8 + b, E_HEALED, k, age, wrong, i >= s0 && i < s1);
                known[r][i] &= (uint8_t)~m;
            }
        }
    }
}
// Page erase, and check that every bit reads 1. If not, erase again and say whether that cured it.
static void erase_page(uint32_t r) {
    uint8_t g[PAGE];
    er(0x81, at(r));
    memset(expct[r], 0xFF, PAGE); memset(known[r], 0, PAGE);
    rd(at(r), g, PAGE);
    uint32_t bad = 0;
    for (uint32_t i = 0; i < PAGE; i++)
        for (uint32_t b = 0; g[i] != 0xFF && b < 8; b++)
            if (!(g[i] >> b & 1)) { bad++; event(r, i * 8 + b, E_ERASE0, 0xFF, 0xFF, 0, false); }
    if (!bad) return;
    er(0x81, at(r));
    rd(at(r), g, PAGE);
    uint32_t left = 0;
    for (uint32_t i = 0; i < PAGE; i++) left += 8 - (uint32_t)__builtin_popcount(g[i]);
    event(r, left, left ? E_REERASE_BAD : E_REERASE_OK, 0xFF, 0xFF, 0, false);
    for (uint32_t i = 0; i < PAGE; i++) known[r][i] = (uint8_t)~g[i];
}
static void write_all(uint32_t r, const uint8_t *d) {
    memcpy(expct[r], d, PAGE); memset(known[r], 0, PAGE);
    wr(at(r), d, PAGE);
    verify(r, 0xFF, 0, PAGE);
}

// ---- One cycle of each kind
static void cycle(uint32_t r) {
    uint32_t k = kind(r);
    if (k == CONV || k == RCONV) {
        uint8_t d[PAGE];
        fixed_pattern(r, d);
        erase_page(r);
        write_all(r, d);
    } else {                                       // append: re-send two bytes that are already there
        uint32_t i = (st.cnt[r] * 2) & 0xFE;
        uint8_t two[2];
        fixed_pattern(r, expct[r]);
        memcpy(two, expct[r] + i, 2);
        wr(at(r) + i, two, 2);
        verify(r, 0xFF, i, i + 2);
    }
    st.cnt[r]++;
}
static void log_step(uint32_t r) {
    uint32_t q = r - 20, k = logk[q], i = 2 * (q >= 2 ? 127 - k : k);
    if (st.cnt[r] >= FILLS) return;
    record(q, st.cnt[r], k, expct[r] + i);
    known[r][i] = known[r][i + 1] = 0;
    wr(at(r) + i, expct[r] + i, 2);
    verify(r, (uint8_t)k, i, i + 2);
    if (++logk[q] == 128) { logk[q] = 0; erase_page(r); st.cnt[r]++; }
}
static void prepare(uint32_t r) {                  // put a page into its starting state
    uint32_t k = kind(r);
    if (k == SPARE) return;
    erase_page(r);
    if (k == LOG) { logk[r - 20] = 0; return; }
    uint8_t d[PAGE];
    fixed_pattern(r, d);
    write_all(r, d);
}

// ---- Measurements. 32 images per check:
//   0-15  hidden erase: page all 00, a 2-byte write cut at HCUT[i] us (12 erasing, 4 writing back)
//   16-27 erase command: page all 00, 81h cut at ECUT[i] us
//   28,29 overwriting: 55 written over AA, then AA over 55, as read
//   30,31 bits that read wrong in any of 500 slow reads: after that overwriting, and after a proper
//         erase and write of the keep pattern
// Each check costs its page about 32 further erase and write cycles, on control pages too.
static const uint16_t HCUT[16] = {160, 170, 180, 190, 200, 210, 225, 240, 260, 300, 350, 430, 515, 525, 535, 550};
static const uint16_t ECUT[12] = {ECUT_LIST};
static void slow_read(uint32_t a, const uint8_t *want, uint8_t *out) {
    static uint8_t b[PAGE];
    memset(out, 0, PAGE);
    uint32_t keep = spi_div(16);                   // the divider that showed marginal bits best
    for (int n = 0; n < 500; n++) {
        rd(a, b, PAGE);
        for (uint32_t i = 0; i < PAGE; i++) out[i] |= b[i] ^ want[i];
        if (!(n & 31)) tick();
    }
    spi_div(keep);
}
static void check(uint32_t r) {
    static uint8_t zero[PAGE], b[PAGE], d[PAGE];
    uint32_t a = at(r);
    res_begin(R_CHECK);
    tl.role = (uint16_t)r; tl.slot = (uint16_t)slot_of(r); tl.info = st.chk[r];
    memcpy(tl.pay, &st.cnt[r], 4);
    for (int i = 0; i < 28; i++) {
        er(0x81, a); wr(a, zero, PAGE);
        if (i < 16) cut(0x02, a, zero, 2, HCUT[i]); else cut(0x81, a, NULL, 0, ECUT[i - 16]);
        rd(a, b, PAGE);
        res_image(b); tick();
    }
    er(0x81, a);
    memset(d, 0xAA, PAGE); wr(a, d, PAGE);
    memset(d, 0x55, PAGE); wr(a, d, PAGE); rd(a, b, PAGE); res_image(b);
    memset(d, 0xAA, PAGE); wr(a, d, PAGE); rd(a, b, PAGE); res_image(b);
    slow_read(a, d, b); res_image(b);
    er(0x81, a); keep_pattern(slot_of(r), d); wr(a, d, PAGE);
    slow_read(a, d, b); res_image(b);
    res_end();
    st.chk[r]++;
    prepare(r);
}
static bool measured(uint32_t r) { return r < 28 && !(r & 1); }
static bool check_due(uint32_t r) {
    if (!measured(r)) return false;
    uint32_t n = st.chk[r], k = kind(r);
    if (k == CONTROL) return n < st.chk[10];       // whenever the top conv page has been checked
    if (n == 0) return true;
    if (k == LOG) return n < NSTEP(log_steps) && st.cnt[r] >= log_steps[n] && logk[r - 20] == 0;
    if (goal(r) == TOP) return n < NSTEP(ladder_steps) && st.cnt[r] >= ladder_steps[n];
    return n < 2 && st.cnt[r] >= goal(r);
}

// ---- LED, USB and progress
enum { WAITING, RUNNING, HOLDING, FAULT, DONE } mode = WAITING;
static const char *why = "";
static void save(void);
static void led(void) {
    uint32_t t = to_ms_since_boot(get_absolute_time());
    bool on = false;
    if (mode == WAITING || mode == HOLDING) on = t % 2000 < 1000;
    else if (mode == FAULT) on = t % 150 < 75;
    else if (mode == DONE) on = true;
    else {
        uint32_t n = 5 - 5 * (st.round / 100) / (TOP / 100 + 1), p = t % 10000;
        on = p / 400 < n && p % 400 < 150;
    }
    gpio_put(PICO_DEFAULT_LED_PIN, on);
}
static bool hold_req, run_req;
#ifdef MINI
static bool sweep_req, break_req;
static int64_t crash(alarm_id_t id, void *u) { (void)id; (void)u; hw_set_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_TRIGGER_BITS); return 0; }
#endif
static void show(void) {
    static const char *m[] = {"WAITING", "RUNNING", "HOLDING", "FAULT", "DONE"};
    printf("%s%s%s  %lu s  round %lu of %lu  resumes %u  error events %u  results %lu of 4096 pages\n", m[mode],
           *why ? ": " : "", why, (unsigned long)run_s(), (unsigned long)st.round, (unsigned long)TOP, st.resumes,
           st.events, (unsigned long)((rptr - RES) / PAGE));
    for (uint32_t r = 4; r < 28; r++)
        printf("  %-6s %s %8lu of %lu, %u wrong\n", (const char *[]){"", "conv", "append", "log", "rconv", "rappnd"}[kind(r)],
               r & 1 ? "keep" : "test", (unsigned long)st.cnt[r], (unsigned long)goal(r), st.errs[r]);
    printf("END\n");
}
static void tick(void) {
    watchdog_update();
    led();
    static char line[12];
    static unsigned n;
    int c = getchar_timeout_us(0);
    if (c == PICO_ERROR_TIMEOUT) return;
    if (c != '\r' && c != '\n') { if (n < sizeof line - 1) line[n++] = (char)c; return; }
    line[n] = 0; n = 0;
    if (!strcmp(line, "STATUS")) show();
    else if (!strcmp(line, "HOLD")) { hold_req = true; printf("will save and hold\nEND\n"); }
    else if (!strcmp(line, "RUN")) { run_req = true; printf("ok\nEND\n"); }
#ifdef MINI
    else if (!strcmp(line, "SWEEP")) sweep_req = true;
    else if (!strcmp(line, "BREAK")) { break_req = true; printf("ok\nEND\n"); }
    else if (!strcmp(line, "RESET")) { printf("ok\nEND\n"); add_alarm_in_us(303300, crash, NULL, true); }
#endif
}
static void fault(const char *w) { why = w; mode = FAULT; for (;;) tick(); }

static void save(void) {
    ev_flush();
    st.busy_min = busy_min; st.busy_max = busy_max; st.ers_min = ers_min; st.ers_max = ers_max;
    busy_min = ers_min = ~0u; busy_max = ers_max = 0;
    res_begin(R_PROGRESS);
    res_image(&st); res_end();
}
// Find the last progress record of this run. Returns false if the area holds no such run.
static bool load(void) {
    static uint8_t d[PAGE];
    bool mine = false;
    uint32_t end = RES;
    for (uint32_t a = RES; a < RES_END; a += PAGE) {
        rd(a, d, PAGE);
        bool blank = true;
        for (uint32_t i = 0; i < PAGE; i++) if (d[i] != 0xFF) { blank = false; break; }
        if (blank) continue;
        end = a + PAGE;
        trailer_t t;
        memcpy(&t, d, PAGE);
        if (t.magic != MAGIC || t.crc != crc32(0, d, PAGE - 4)) continue;
        if (t.run != RUN_TAG) {
            if (t.run != 0x494E494Du) fault("results of another run are here");
            return false;                          // leftovers of a miniature run: start afresh
        }
        mine = true; seq = t.seq + 1; t_before = t.t_s;
        if (t.type == R_PROGRESS && a > RES) {
            rd(a - PAGE, d, PAGE);
            if (crc32(0, d, PAGE) == t.data_crc) memcpy(&st, d, PAGE);
        }
        if (t.type == R_DONE) { rptr = end; mode = DONE; }
        if (!(a & 0xFFFF)) tick();
    }
    rptr = end;
    return mine;
}
static void erase_results(void) {
    for (uint32_t a = RES; a < RES_END; a += SECTOR) { er(0x20, a); tick(); }
    rptr = RES; seq = 0;
}
// Everything saved must read back with good checksums before the loader is deleted.
static bool results_good(void) {
    static uint8_t d[PAGE];
    uint32_t next = 0, c = 0, n = 0;
    for (uint32_t a = RES; a < rptr; a += PAGE) {
        rd(a, d, PAGE);
        const trailer_t *t = (const trailer_t *)d;
        if (t->magic == MAGIC && t->crc == crc32(0, d, PAGE - 4)) {
            if (t->seq < next) return false;
            uint8_t b[PAGE];
            c = 0;
            uint32_t im = t->nimg, want = t->data_crc;
            next = t->seq + 1; n++;
            for (uint32_t j = im; j; j--) { rd(a - j * PAGE, b, PAGE); c = crc32(c, b, PAGE); }
            if (im && c != want) return false;
        }
        tick();
    }
    return n == seq || st.resumes;                 // a resume may leave one unfinished record behind
}
#if !PICO_NO_FLASH
static void delete_loader(void) {
    uint8_t b[PAGE];
    for (uint32_t a = 0; a < LOADER_END; a += SECTOR) {       // sector 0 first: that stops it booting
        op1(0x06); cs(0); head(0x20, a); cs(1); wait_idle(); tick();
    }
    rd(0, b, PAGE);
    for (uint32_t i = 0; i < PAGE; i++) if (b[i] != 0xFF) fault("loader not deleted");
}
#endif

#if PICO_NO_FLASH
#define delete_loader() ((void)0)
#endif
#ifdef MINI
static void sweep(void) {                          // how fast does each kind of erase flip bits?
    static uint8_t zero[PAGE], b[PAGE];
    uint32_t a = at(31);
    static const uint16_t t[] = {150, 170, 190, 210, 230, 250, 300, 400, 420, 440, 460, 480, 500, 520, 540, 560, 600, 650};
    for (unsigned i = 0; i < sizeof t / sizeof t[0]; i++) {
        uint32_t n[2];
        for (int e = 0; e < 2; e++) {
            er(0x81, a); wr(a, zero, PAGE);
            if (e) cut(0x81, a, NULL, 0, t[i]); else cut(0x02, a, zero, 2, t[i]);
            rd(a, b, PAGE);
            n[e] = 0;
            for (uint32_t j = 0; j < PAGE; j++) n[e] += (uint32_t)__builtin_popcount(b[j]);
        }
        printf("%5u us: write %4lu  erase command %4lu of 2048 bits are 1\n", t[i], (unsigned long)n[0], (unsigned long)n[1]);
        tick();
    }
    er(0x81, a);
    printf("END\n");
}
#endif

int main(void) {
    gpio_init(PICO_DEFAULT_LED_PIN); gpio_set_dir(PICO_DEFAULT_LED_PIN, GPIO_OUT);
    adc_init(); adc_set_temp_sensor_enabled(true); adc_gpio_init(29);
    stdio_init_all();
    spi_start();
    bool was_watchdog = watchdog_caused_reboot();  // otherwise the power was interrupted
    watchdog_enable(8000, true);

    const uint8_t j = 0x9F, u = 0x4B;
    uint8_t id[3], uid[12];
    cs(0); xfer(&j, NULL, 1); xfer(NULL, id, 3); cs(1);
    cs(0); xfer(&u, NULL, 1); xfer(NULL, uid, 12); cs(1);
    if (id[0] != 0x68 || id[1] != 0x10 || id[2] != 0x15) fault("not a BY25Q16AW");
    if (!board_ok(uid + 4)) fault("not the board this test is for");

    while (to_ms_since_boot(get_absolute_time()) < 10000 || hold_req) {
        tick();
        if (run_req) { run_req = hold_req = false; }
#ifdef MINI
        if (sweep_req) { sweep_req = false; sweep(); hold_req = true; }
#endif
    }
    bool resumed = load();
    if (mode != DONE) {
        mode = RUNNING;
        if (!resumed) {
            erase_results();
            res_begin(R_START);
            memcpy(tl.pay, HCUT, sizeof HCUT); memcpy(tl.pay + 32, ECUT, sizeof ECUT);
            uint32_t cfg[4] = {UNIT, FILLS, RESTED, TEST};
            memcpy(tl.pay + 64, cfg, sizeof cfg);
            res_end();
        } else {
            st.resumes++;
            res_begin(R_RESUME); tl.info = was_watchdog; res_end();
        }
        for (uint32_t r = 0; r < 28; r++) { prepare(r); tick(); }
        uint32_t next_save = to_ms_since_boot(get_absolute_time()) + SAVE_MS, next_rest = 0;
        bool more = true;
        while (more) {
            bool checked = false;
            more = false;
#ifdef MINI
            if (break_req) {                       // proves the error check works: damage a page unannounced
                uint8_t v = expct[19][100] ^ 0x81;
                wr(at(19) + 100, &v, 1);
                break_req = false;
            }
#endif
            for (uint32_t r = 0; r < 28; r++) if (check_due(r)) { check(r); checked = true; }
            for (uint32_t r = 4; r < 20; r++) if (st.cnt[r] < goal(r)) { cycle(r); more = true; }
            if (st.round < TOP) st.round++;
            while (st.log_app < (uint32_t)((uint64_t)st.round * (128u * FILLS) / TOP)) {
                for (uint32_t r = 20; r < 24; r++) if (!check_due(r)) log_step(r);
                st.log_app++; more = true;
            }
            uint32_t now = to_ms_since_boot(get_absolute_time());
            for (uint32_t r = 20; r < 24; r++)     // a resume restarts part-filled pages: catch up
                if (st.round >= TOP && st.cnt[r] < FILLS) { if (!check_due(r)) log_step(r); more = true; }
            if ((int32_t)(now - next_rest) >= 0) {
                for (uint32_t r = 24; r < 28; r++) if (st.cnt[r] < goal(r)) cycle(r);
                next_rest = now + 2000;
            }
            for (uint32_t r = 24; r < 28; r++) if (st.cnt[r] < goal(r)) more = true;
            for (uint32_t r = 0; r < 28; r++) if (check_due(r)) more = true;
            if (checked || hold_req || (int32_t)(now - next_save) >= 0) {   // more often while counts are low
                save(); next_save = now + (st.round < 10 * UNIT ? SAVE_MS / 5 : SAVE_MS);
            }
            if (hold_req) {
                mode = HOLDING;
                while (!run_req) tick();
                run_req = hold_req = false; mode = RUNNING;
            }
            tick();
        }
        // Leave every used page holding the keep pattern, properly erased and written once.
        for (uint32_t r = 0; r < 28; r++) {
            uint8_t d[PAGE];
            keep_pattern(slot_of(r), d);
            erase_page(r); write_all(r, d);
        }
        save();
        res_begin(R_KEEP);                         // images: bits wrong in 500 slow reads, by role
        for (uint32_t r = 0; r < 28; r++) { uint8_t b[PAGE]; slow_read(at(r), expct[r], b); res_image(b); }
        res_end();
        if (!results_good()) fault("results did not check");
        res_begin(R_DONE); res_end();
        mode = DONE;
    }
    delete_loader();
    for (;;) tick();
}
