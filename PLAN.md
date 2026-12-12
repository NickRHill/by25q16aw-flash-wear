# Plan of the flash wear experiment

This is the plan for an endurance test on the BYTe BY25Q16AW flash chip of one RP2040 board, written before the main run so that the predictions cannot be fitted to the results; since the run, only the board's serial number, one cross-reference and the closing paragraph have changed. The test permanently wears out the last two sectors (8 KB) of that board's flash, over about 12 hours.

## Background

The experiment follows from one finding: on this chip every write erases and rewrites its whole 256-byte page, however few bytes are sent.

- A 2-byte append to a page is therefore a read, a hidden erase and a rewrite of all 2048 bits. On the Winbond and GigaDevice chips we tested, no bit outside the bytes sent was disturbed.
- The datasheet gives "Typical 10k Program-Erase cycles on any sector". It does not say how these hidden erases count.
- A log of 2-byte records makes 128 writes to a page for each erase command. If each one wears the page like a full cycle, a page lasts for 10,000 records. If they cost nothing, it lasts for 1.28 million.

The evidence for the hidden erase is in the companion project [qspi-flash-write-probe](https://github.com/NickRHill/qspi-flash-write-probe). This plan calls it the hidden erase; `README.md` calls it the write's erase step.

## Questions

The experiment is designed to answer six questions, each tied to a comparison between pages.

1. Does an append wear a page as much as a conventional cycle (erase command, then a full write)?
2. Does overwriting without an erase command become unreliable before the erase command does?
3. Do bits that go 0→1→0 in a cycle wear more than bits that stay at 1 (1→1→1)?
4. In a real log, does wear follow the number of rewrites a bit has had, or its position in the page?
5. Do errors creep in when the chip copies a page over and over?
6. Does worn flash lose data sooner when it is left alone?

## Predictions

These are our expectations from published work, with the result that would prove each one wrong.

| Question | We expect | Evidence against |
|---|---|---|
| 1. Append against full cycle | Append wears less, but not zero: its erase is much shorter | Both kinds of page slow down equally at equal counts, or the append pages don't change at all |
| 2. Overwriting fails first | Yes: the hidden erase has little time in hand, so incomplete flips rise first | The erase command fails first, or neither changes |
| 3. 0→1→0 against 1→1→1 | 0→1→0 wears more: more charge crosses the insulation | Equal wear, or more in the bits that stay at 1 |
| 4. Rewrites or position | Rewrites | Forward and backward pages show the same map |
| 5. Copying errors | None or very few before 100,000 cycles | Wrong bits in bytes that weren't sent, early on |
| 6. Fading | Worse with wear; stored 0s drift to 1 | No difference between levels after a year |

It is quite possible that nothing fails outright. A hobby test of a [Puya chip](https://hackaday.io/page/6060) with a similar page erase ran for 8.5 million cycles before its first error. That is why wear is measured by erase speed and not only by counting failures.

## Published basis

The design borrows its methods from published flash tests and manufacturers' notes.

- **Wear slows erasing.** In the [Flashmark paper](https://alexmilenkovich.github.io/publications/files/ppbram_dac20.pdf) the time to erase every cell in a segment rose from 35 µs when fresh to 115 µs at 20,000 cycles and 811 µs at 100,000. That was a different chip, but the same method: cut an erase short and count the bits that have flipped.
- **Failures are usually single bits that won't erase.** [TI](https://www.ti.com/document-viewer/lit/html/SLAA334B/flash-endurance-slaa3341682) says so for the MSP430, and a [PIC32 test](https://hackaday.com/2014/12/04/flash-memory-endurance-testing) saw only that kind.
- **Rest helps.** TI reports that a delay of one or two seconds between cycles raises endurance. Non-stop cycling therefore overstates wear.
- **Wear shortens storage.** [Infineon](https://www.infineon.cn/assets/row/public/documents/10/42/infineon-an99121-practical-guide-to-endurance-and-data-retention-applicationnotes-en.pdf) gives typical retention at 55 °C as 20 years when new, 10 years after 1,000 cycles and 1 year after 10,000.
- **Wearing blocks by different amounts is standard practice**, described in [Renesas R10AN0038](https://www.renesas.com/en/document/apn/nor-flash-data-retention-and-endurance).

## Page groups

The two sectors hold 32 pages, scattered so that no group sits together, and the groups are cycled in turn under the same conditions.

| Group | Pages | One cycle | Cycles |
|---|---|---|---|
| Control | 4 | none | 0 |
| Conventional | 8 | page erase command (81h), then write 256 bytes | two pages each at 1,000, 10,000, 100,000 and 1 million |
| Append | 8 | re-send 2 bytes already in the page; no erase command | the same four levels |
| Log | 4 | 128 records of 2 bytes, then an erase command | 10,000 fills, or 1.28 million appends |
| Rested | 4 | two conventional pages and two append pages, 2 s between cycles | 10,000 |
| Spare | 4 | none | 0 |

- **Test and keep pages.** One page of each pair is a test page, measured during the run. The other is a keep page: it is only cycled, and is saved for the storage checks.
- **The conventional cycle includes a hidden erase too**, because the chip performs one on every write. There it acts on a page that is already blank.
- **Two of the log pages are filled backwards**, from the last record to the first. This separates wear from position (question 4).

## Bit patterns

Every bit's value comes from a formula, so its full history can be calculated afterwards without the board counting anything.

- **Conventional and append pages** hold a fixed, random-looking pattern with four 0s and four 1s in every byte. The 0 bits go 0→1→0 in each cycle and the 1 bits go 1→1→1. The second page of each pair holds the complement.
- **Log pages** change on every fill. Each bit is 0 in a set number of every 8 fills, from none to all 8, at scattered fills. The first record in a page is rewritten 127 times per fill and the last is never rewritten, so one page covers a wide grid of histories.

For each bit, `host/decode.py` works out four counts: hidden erases as 0→1→0, hidden erases as 1→1→1, erase commands on a 0, and erase commands on a 1. These are the axes for the wear maps.

## Measurements

Each test page is measured when fresh and again at fixed cycle counts, using 28 interrupted operations and four checks of complete ones.

| Measurement | Method | What it shows |
|---|---|---|
| Hidden erase speed | Page all 0s; 2-byte write cut by a software reset at 12 delays, 160 to 430 µs | How much time overwriting has in hand |
| Write-back speed | The same, at 515 to 550 µs | Whether 0s are restored more slowly |
| Erase command speed | Page all 0s; command 81h cut at 12 delays, 440 to 1500 µs | Wear as seen by a proper erase |
| Overwriting | 55 over AA, then AA over 55 | Bits that fail to change without an erase command |
| Holding | 500 slow reads, after overwriting and again after a proper erase and write | Bits that are only just readable |

- **When:** the million-cycle pages at 0, 1,000, 3,000, 10,000, 30,000, 100,000, 300,000 and 1 million cycles; the log pages at 0, 10, 100, 1,000, 3,000 and 10,000 fills; the others at the start and the end. One pair of control pages is measured alongside the million-cycle pages, to show any drift from temperature or time.
- **Cost:** each measurement adds about 32 erase and write cycles to its page. This matters only at the 1,000 level, where two measurements add about 6%. Keep pages are never measured. The measured control pages take about 256 such cycles in all; their keep pages take none.
- **Fresh values on this board:** a hidden erase flips most bits between 170 and 250 µs, and has flipped all of them by 400 µs. The erase command flips most between 460 and 540 µs, and all by 600 µs.

## Error tracking

After every cycle the whole page is read and compared with what it should hold.

Each wrong bit is recorded once with its page, position, direction (0→1 or 1→0), cycle number, whether its byte was one of those sent, and how many appends ago it was written. It is read three more times to separate a fleeting misread from a stored error. It is then left alone, so we can see whether the chip copies the error forward or heals it.

If a bit fails to erase, the command is repeated once. That separates a bit that needed a second try from one that is worn out.

If no copying errors appear, the run still sets a limit. The append and log pages copy about 15 billion bits between them, so a clean result would mean an error rate below about 2 in 10 billion per bit copied (95% confidence).

## Running the test

The firmware needs no computer: it starts 10 seconds after power-up and stops by itself.

- It copies itself from flash to RAM and never reads flash for its own use again.
- It runs only on the board whose flash ID it was built for, and can write only to the two test sectors and the results area. Any other board gives the fault signal.
- It saves progress every 5 minutes, every minute at first, and after every measurement. Each save goes to a fresh page. After a power cut it resumes from the last save, so a few minutes of cycles may go uncounted; the number of resumes is recorded.
- When the results have been checked it erases its own loader, so the test can never run twice. The board then powers up in BOOTSEL mode.

| LED | Meaning |
|---|---|
| Slow on and off | Waiting to start, or on hold |
| 5 short blinks every 10 s, falling to 1 | Running; each blink is a fifth of the work left |
| Rapid flashing | Fault; nothing more will be written |
| Steady on | Finished and checked; safe to disconnect |

**Power:** USB, with a 1.5 Ah lithium-ion cell feeding VSYS through a Schottky diode as backup. While USB is present it supplies the board, because its voltage is higher. The diode stops USB charging the cell. Use a protected cell, or disconnect it once the test is over, since the board keeps drawing current.

**Optional USB serial commands:** `STATUS`, `HOLD` (save and pause) and `RUN`.

## Results and analysis

Results are stored in flash from 080000 to 180000, well clear of the firmware, with a checksum on every record.

```
picotool save -r 10080000 10180000 dump.bin
host/decode.py dump.bin results/main
```

| File | Contents | Chart |
|---|---|---|
| `checks.csv` | Bits flipped at each cut delay, and the overwriting and holding checks | Erase speed against cycles, one line per group |
| `bits.csv` | Each measured bit's history and the delay at which it flipped | Wear maps; 0→1→0 against 1→1→1 |
| `events.csv` | Every wrong bit | Errors against cycles, and against rewrites |
| `progress.csv` | Counts, temperature, supply voltage, shortest and longest busy times | Drift during the run |
| `keep.csv` | Final state, wear and expected pattern of every page | Reference for the storage checks |

Question 1 is settled mainly by the slowest bits. We compare the delay needed to flip all, and all but a few, of the bits in the append and conventional pages at equal cycle counts, allowing for any drift in the controls.

## Storage checks

Keep pages are written once at the end of the run and from then on are only read, because any write would refresh the whole page.

Each holds a new pattern, half 0s and half 1s, unrelated to its cycling pattern. The first reading is taken by the firmware as it finishes. Later readings are due after a day, a week, and 1, 3, 6 and 12 months, with the board at room temperature and the room temperature noted. Each reading is 500 slow reads per page.

## Limits of the design

The results will describe one chip, cycled quickly at room temperature, and should be read that way.

- One chip cannot show how much chips vary. Two pages at each level show only roughly how much pages vary.
- A million cycles in 12 hours is far harsher than years of logging. The rested pages show how much, but only up to 10,000 cycles.
- The chip's own logic sits between us and the cells. If it lengthens its pulses as cells wear, we will see longer busy times, not slower cells.
- Cut delays are 10 to 15 µs apart at best, so smaller shifts in a single bit are not visible. Averages over many bits are finer.
- The cell type (floating gate or SONOS) is unknown, and this test cannot identify it alone. The same test on a chip of known type would give a comparison.

## Rehearsals

Before the main run, the whole process is rehearsed with every count divided by 1,000, on two scrap sectors (1E0000 to 1E1FFF).

Five rehearsals have been run, taking about 2 minutes each. Their dumps are in `results/trials/`.

- **Records:** every checksum was good, and at the end every page held the right pattern when read back by the boot ROM.
- **Error detection:** two bits deliberately corrupted in an append page were reported on the next cycle. The chip copied both errors forward for 78 cycles, until their bytes were sent again.
- **Interruption:** the third rehearsal was reset three times in mid-operation. It resumed each time and finished with no errors.
- **Power cut:** in the fourth, USB was pulled while a measurement was being saved, with 30 of its 33 pages written. The firmware ignored the unfinished record, resumed from the last save, repeated three measurements and finished with no errors.
- **Battery:** in the fifth, USB was pulled partway through with the battery fitted. The supply fell from 4.8 V to 4.0 V and recovered, with no restart and no errors.
- **Finishing:** the loader was deleted and the board came up in BOOTSEL mode. With the start of flash blank, `picotool info` no longer shows a flash ID; that is normal.
- **Formulas:** the decoder's patterns match the C source exactly, and its bit histories match a brute-force count.

The rehearsals also gave two baselines for judging the main run:

- **Repeatability:** the delay at which half the bits have flipped moved later by about 2 µs on the control pages over a 2-minute rehearsal, and by 3 to 4 µs on the two pages that had 1,000 cycles. That hint of wear is too small to rely on. A shift has to be clearly larger than the controls' to count as wear.
- **Incomplete flips when fresh:** overwriting left 40 of 1,228,800 bits wrong, about 1 in 31,000. Question 2 therefore looks for a rise above that rate, not for the first wrong bit.

The main run took place from 13:22 UTC on 11 December 2026 to 01:03 on the 12th; its results are in `README.md`.
