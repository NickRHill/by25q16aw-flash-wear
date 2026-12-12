# What appending costs: a wear test of the BY25Q16AW flash on a Pico-compatible board

We wore out two sectors of the BYTe BY25Q16AW flash chip on an RP2040 board, cycling pages in different ways up to a million times, to find out how much endurance is used by appending a few bytes at a time. On this chip every write command erases and rewrites the whole 256-byte page, regardless of how many or few bytes the command contains. We found that each write, even of a single byte, uses about a sixth as much of the page's endurance as a full erase-and-write cycle, so filling a page with 128 two-byte records costs about 21 cycles of wear per fill. Overwriting without an erase, which the datasheet does not allow, was the first thing to show wear. Erasing then writing never failed, and after a million cycles the erase command still cleared every bit within 1 ms of its 9.8 ms. The plan, written before the run, is in `PLAN.md`; storage checks of the worn pages continue in `results/retention/RETENTION.md`.

## Findings

The questions were set before the run, in `PLAN.md`; the sections after the table give the evidence.

| Question | Result |
|---|---|
| 1. Does an append wear a page as much as a full cycle? | No, about a sixth as much (95% range: a ninth to a fifth). An erase command does about 5 times the wear of a write. |
| 2. Does overwriting fail before the erase command? | Yes, when overwriting is used as a probe outside the datasheet's terms: failures began after about 100,000 full cycles, and by a million 4.7% of bits failed to change. Erasing then writing, the defined use, never produced an error. |
| 3. Do bits going 0→1→0 wear more than bits staying at 1? | No consistent answer: the difference reverses depending on how it is measured. |
| 4. Does wear follow a record's rewrites or its position? | Its rewrites, though the effect is small: on both log pages the records written first wore most, wherever they sat on the page. |
| 5. Does the write's read-and-rewrite of the page ever corrupt a bit? | No: none in about 15 billion bit copies, so below 2 in 10 billion per bit (95% confidence). |
| 6. Does worn flash lose data sooner? | Too early to tell. No bit has changed yet. |

The chip did far better than its datasheet figure of "Typical 10k Program-Erase cycles". After a million full cycles the erase command still cleared every bit within 1 ms, though the command takes 9.8 ms, and data written after an erase read back perfectly. This is one chip, cycled quickly, so it is not a figure to design to.

The chip's own timing did not change as it wore: writes took 1.71 to 1.83 ms and erase commands 9.80 to 9.83 ms from start to finish, so it does not seem to lengthen its pulses to make up for wear.

![Wear against writes for each kind of use](results/main/analysis/fig2_wear.png)

## Background

This chip is fitted to some RP2040 boards that are compatible with the Raspberry Pi Pico; Raspberry Pi's own boards use Winbond flash.

On the BY25Q16AW a write command, even one carrying a single byte, reads the page, erases all of it and writes it back with the new bytes in place. The wear measurements here used writes of 2 and 256 bytes; a 1-byte write starts the same whole-page erase. We call this the write's erase step. The evidence is in the companion project [qspi-flash-write-probe](https://github.com/NickRHill/qspi-flash-write-probe). On the Winbond and GigaDevice chips we tested, a write leaves the bytes it was not sent untouched. This experiment measured wear only on the BY25Q16AW.

That matters to anyone storing logs or settings in the Pico's own flash. A log of 2-byte records makes 128 writes to a page between erase commands. If each write wore the page like a full cycle, the datasheet's 10,000 cycles would cover only 78 fills of a page, or 10,000 records.

## How wear was measured

Wear was measured as the time a page's bits take to erase, which lengthens as the cells wear.

![How the measurement works](results/main/analysis/fig1_method.png)

- **The write's erase step:** the page is first written to all 0s. Then an ordinary 2-byte write is sent and stopped by a software reset at one of 12 delays between 160 and 430 µs. Reading the page back shows how many bits the write had erased by then. On a fresh page, half the bits had erased by about 195 µs after the write command.
- **The erase command:** the same, with the page erase command (81h) cut at 12 delays between 440 and 1500 µs.
- **Overwriting:** 55 written over AA, then AA over 55, with no erase command between. The bits that fail to change are counted.
- **Reading back:** 500 slow reads, counting bits that ever read wrong.

The two measures agree closely. On every page the halfway point moved by almost the same amount by both measures: 34.3 and 35.1 µs on the full-cycle page at a million cycles. That suggests the measurement sees the cells themselves, not the details of one operation.

## Wear by kind of use

Pages were cycled in three ways: full cycles (erase command, then write), appends (write only) and logging (128 appends, then an erase command).

| Page | Cycles | Slowdown at the halfway point (µs) | Slowdown of the slowest 1% (µs) |
|---|---|---|---|
| Full cycle | 100,000 | 8.2 and 10.3 (two pages) | 18 and 22 |
| Full cycle | 1,000,000 | 34.3 | 68 |
| Append | 100,000 | 3.0 and 6.8 (two pages) | 8 and 14 |
| Append | 1,000,000 | 15.1 | 32 |
| Log | 10,000 fills (1.28 million appends) | 9.5 forwards, 19.8 backwards | 22 and 43 |
| Control | 0 | within ±1 | within ±6 |

All figures are corrected for temperature and the first-measurement offset (§analysis-method). The uncertainty on each halfway figure is about ±1 µs for that page, and different pages wearing the same way differ by about 1.5 µs.

One model fits all 30 measurements of the full-cycle, append and log pages. In it, wear grows with the square root of the number of writes and erase commands, and an erase command counts as 5.2 writes (95% range 3.7 to 7.8). A write counts the same whether it carries 2 bytes or all 256.

- **One append** costs about 0.16 full cycles (0.11 to 0.21).
- **One fill of a log page** (128 appends and an erase command) costs about 21 full cycles (15 to 28).
- **The log pages agree with the model on average.** It predicts 15.7 µs; they measured 9.5 and 19.8. Why the two differ so much is not known (§log-pages).

## Overwriting

The chip's defined use is to erase a page and then write it, and used that way it never produced an error in this test.

Section 7.4.1 of the datasheet allows writing only to "previously erased (FFh) memory locations". The test made more than 2.2 million erase-and-write cycles, read back the whole page after every one, and never found a wrong bit. After their final erase and write, every page also read back perfectly in 500 slow reads. The log pages, which write each record into erased bytes, made 5 million appends without an error. Even the append pages, which re-send bytes already written and so are strictly outside the datasheet's terms, gave no errors.

The overwrite test goes deliberately outside the defined use: it writes new data over old without an erase command. On this chip that relies on the write's erase step, which the datasheet does not describe. We use it as a probe of wear because the write's erase step is far shorter than the erase command, so weakening cells show there first. The failures below describe that probe, not the chip in its defined use. Overwriting was the first operation to show wear.

![Overwrite failures](results/main/analysis/fig3_overwrite.png)

- **Fresh pages:** no failures in 57,344 bits in the main run, and about 1 in 31,000 across the rehearsals.
- **Full cycles:** 3 failures in 4,096 bits at 100,000 cycles, 18 at 300,000 and 194 (4.7%) at a million.
- **Appends:** 2 at 300,000 and 4 at a million.
- **Log pages:** 2 and 18 after 10,000 fills.
- **Every failure was a bit that stayed 0**: the write's erase step had not erased it.

The failing bits were mostly ones that erased slowly: a typical failing bit erased more slowly than about 90% of the bits on its page. They were not always the very slowest, because a single bit's timing varies from one attempt to the next (§analysis-method).

A design that relies on overwriting without an erase would see failures like these as its pages wore.

## Log pages

Each log page held 128 two-byte records, written in turn, then erased; one page was filled forwards and one backwards.

![Wear by record in the log pages](results/main/analysis/fig4_log_records.png)

- **Records written first wore most, on both pages.** On the forward page the first 64 records slowed by about 12 µs and the last 32 by about 6. On the backward page, where the first records sit at the other end of the page, the figures were about 21 and 17. Wear follows a record's history, not its position.
- **The difference is small next to the wear of the whole page.** Even the last records, rewritten far less often, wore about half to four-fifths as much as the first. Every append erases the whole page, so every cell goes through the erase whether or not its data changes.
- **The backward page wore twice as much as the forward one** overall (19.8 against 9.5 µs). This is larger than the spread seen between other pages, but there is one page of each, so it may be a property of those two pages and not of the direction. A test with several pages each way would settle it.

## Bit histories

We compared bits that flipped in each cycle with bits that stayed at 1, and the answer depended on how it was measured.

![Bit histories by measuring method](results/main/analysis/fig5_bit_history.png)

On the full-cycle page, bits that stayed at 1 looked about 10 µs more worn by the write's erase step, but slightly less worn by the erase command. On the forward log page it was the other way round. A difference in accumulated wear should not reverse with the measuring method. These differences more likely reflect the state each cell is in when a measurement starts, so we do not draw conclusions about which kind of event wears a cell more. Only whole-page figures, where the two measures agree, are used for the findings.

## Rest between cycles

Pages cycled with 2 seconds between cycles wore about as much as pages cycled without a break, at 10,000 cycles.

| Page | Slowdown at the halfway point (µs) | Without rests (µs) |
|---|---|---|
| Full cycle, rested | 2.5 ± 1.8 | 2.5 and 4.4 |
| Append, rested | 1.9 ± 1.7 | 2.6 and 2.6 |

At this level of wear the effect, if any, is smaller than the measurement can show. TI's finding that rest raises endurance (§references) concerned failures at much higher wear.

## Storage checks

The worn pages now hold a known pattern and are only read, to see whether worn cells lose their data sooner.

Each page was read 500 times as the run finished. Each later reading reads it once through the boot ROM and 500 times at each of three SPI speeds. So far no bit has changed. Readings are due at 1 week and at 1, 3, 6 and 12 months. They are listed in `results/retention/RETENTION.md`, with every bit in `results/retention/readings.csv`.

## Analysis method

The analysis was planned to separate wear from noise, temperature and differences between pages; `host/analyse.py` does all of it from the raw dump.

- **No assumed distribution.** The halfway and 99% points are read from the fraction of bits erased at each delay, interpolated on a probit scale. Normal and log-normal shapes both fitted poorly. Uncertainties come from resampling the page's bits (300 bootstrap samples).
- **Gauge noise:** the control pages, measured 8 times without cycling, repeat to 0.46 µs at the halfway point after correction.
- **First-measurement offset:** each page's first measurement read 2.0 ± 0.4 µs earlier than later ones, even on the controls, so it is subtracted.
- **Temperature:** 0.29 ± 0.07 µs slower for each degree colder, measured with the chip's own sensor. The room fell from about 21 °C to 15 °C during the run.
- **Differences between pages:** pages measured at the same count on the same schedule differ by about 1.5 µs. This is included in every comparison between pages.
- **Single bits are unreliable:** on an untouched page only 45% of bits erase in the same interval when measured twice, 47% move by one interval and 8% by more. Comparisons therefore use groups of bits.
- **The model** is fitted by weighted least squares on the 30 page measurements, with a profile-likelihood range for the erase-command weight. A version with separate weights for each kind of event, fitted bit by bit, was dropped: it relied on the group differences that reverse with the measuring method (§bit-histories).

## Limits

The results describe one chip, cycled quickly, at 15 to 21 °C.

- **One chip** cannot show how much chips vary, and one or two pages per condition show only roughly how much pages vary.
- **Fast cycling:** a million cycles in 12 hours is far harsher than years of logging. Rest made no difference that we could see, but that was tested only to 10,000 cycles.
- **Coarse timing:** cut points 10 to 80 µs apart limit what single bits can show. Whole pages are measured much more finely.
- **No failures of the erase command**, so the test says nothing about where this chip's real endurance limit lies.
- **Storage:** how long worn pages keep their data is not yet known; the checks run for a year.

## Practical advice

These points follow from the results for anyone storing data in a BY25Q16AW.

- **Count every write to a page as wear**, at about a sixth of a full cycle each, even if it writes a single byte.
- **Budget a log by fills, not by erase commands.** Filling a page with 128 two-byte records cost about 21 cycles of wear per fill here. Spreading the log over more sectors, or writing larger records less often, reduces it.
- **Erase before rewriting.** The datasheet does not allow overwriting, and it was the first thing to fail as the pages wore.
- **Treat the generous endurance seen here as a margin, not a specification.** It comes from one chip and does not yet include storage time.

## Reproducing the test

The firmware wears out flash permanently, so it is built for one board only and refuses to run on any other.

```
picotool info                        # note the board's "flash id"
cmake -S . -B build -DPICO_BOARD=pico -DBOARD_ID=<flash id>
cmake --build build
```

- `flash_wear_mini_ram.uf2`: a 2-minute rehearsal with every count divided by 1,000, run from RAM on two scrap sectors (1E0000 to 1E1FFF); `picotool load -x`.
- `flash_wear_mini.uf2`: the same rehearsal from flash, which ends by erasing its loader. Clear the results area first with `picotool erase -r 10080000 10180000`.
- `flash_wear.uf2`: the full 12-hour run on the last two sectors. It starts 10 seconds after power-up; the LED signals are in `PLAN.md`. It ends by erasing its own loader.
- `flash_read.uf2`: the read-only reader for the storage checks, loaded into RAM by `host/retention.py`.

After the run, with the board in BOOTSEL mode:

```
picotool save -r 10000000 10200000 flash.bin
gzip -k flash.bin
dd if=flash.bin of=results.bin bs=4096 skip=128 count=256
host/decode.py results.bin results/main
host/analyse.py flash.bin.gz results/main/analysis
host/charts.py flash.bin.gz results/main/analysis
host/retention.py --board <flash id> --room <average °C since the last reading>
```

The host scripts need Python 3 with numpy, scipy, matplotlib and pyserial. The run reported here used this source, except that the board ID was then written into the code.

## Repository layout

Everything needed to repeat the run or the analysis is here, with every result.

- `src/flash_wear.c`: the test firmware. `src/flash_read.c`: the read-only reader.
- `host/decode.py`: turns the results area into CSV files. `host/analyse.py` and `host/charts.py`: the analysis and figures. `host/retention.py`: storage checks.
- `results/main/`: the dump of the whole flash after the run, the decoded CSV files and `analysis/` (figures, `summary.json`, `pages.csv`, `groups.csv`). `bits.csv` is not stored; `host/decode.py` recreates it.
- `results/trials/`: the five rehearsals. `results/retention/`: the storage checks.
- `PLAN.md`: the plan and predictions, written before the run.

## Licence

MIT; see `LICENSE`. `pico_sdk_import.cmake` is from the Raspberry Pi Pico SDK under its BSD licence.

## References

These are the sources cited above, with the companion project.

- BYTe Semiconductor, BY25Q16AW datasheet, Rev 2.0: https://www.byte-semi.com/wp-content/uploads/BY25Q16AW.pdf (features list; section 7.4.1, Page Program).
- Texas Instruments, application report SLAA334B on MSP430 flash endurance, including the effect of rest between cycles: https://www.ti.com/document-viewer/lit/html/SLAA334B/flash-endurance-slaa3341682
- [qspi-flash-write-probe](https://github.com/NickRHill/qspi-flash-write-probe): the measurements that show the write's erase step on this chip and how other chips differ.
