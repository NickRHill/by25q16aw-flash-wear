#!/usr/bin/env python3
"""Take a storage reading of the worn sectors and update results/retention/.

  host/retention.py --board ID --room 17 [--reader build/flash_read.uf2] [--port /dev/ttyACM0]
  host/retention.py --rebuild             only regenerate RETENTION.md from readings.csv

The board must be connected by USB (any mode). --board is its flash ID (or set FLASH_WEAR_BOARD); --room
is the average room temperature (degC) since the previous reading, which governs fading. picotool is
taken from $PICOTOOL or the PATH.

Reads nothing but flash: the two sectors are first copied by the boot ROM (picotool save), then read
500 times per page at three SPI speeds by results/flash_read.uf2, which runs from RAM and contains no
write or erase command. The baseline is the firmware's own reading as it finished the run.
"""
import argparse, csv, datetime as dt, gzip, os, struct, subprocess, sys, time
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import decode as D

ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, 'results', 'retention')
PT = os.environ.get('PICOTOOL', 'picotool')
DUMP = os.path.join(ROOT, 'results', 'main', 'flash-2026-12-12.bin.gz')
START = dt.datetime(2026, 12, 11, 13, 22, 6, tzinfo=dt.timezone.utc)     # main run started
BASE = 0x1FE000
ROLE = {D.slot_of(r): r for r in range(32)}
FIELDS = ['utc', 'days_since_written', 'room_c', 'chip_c', 'method', 'slot', 'address', 'role', 'kind', 'use',
          'cycles', 'wrong', 'zero_read_as_1', 'one_read_as_0', 'bits']


def expected():
    """Pattern each page should hold: the keep pattern, or for never-used pages their content at the end."""
    full = gzip.open(DUMP).read()
    return {s: (D.keep_pattern(s) if ROLE[s] < 28 else full[BASE + s * 256:BASE + s * 256 + 256]) for s in range(32)}, full


def run_info(full):
    R = list(D.records(full[0x80000:0x180000]))
    keep = next(r for r in R if r['type'] == 'keep')
    prog = [r for r in R if r['type'] == 'progress'][-1]['img'][0]
    return keep, START + dt.timedelta(seconds=keep['t']), struct.unpack_from('<32I', prog)


def compare(exp, a, o):
    z1 = bytes(x & ~e & 255 for x, e in zip(o, exp))       # stored 0, read as 1 at least once
    o0 = bytes(~x & e & 255 for x, e in zip(a, exp))       # stored 1, read as 0 at least once
    return z1, o0


def row(utc, written, room, chip, method, s, z1, o0, cnt):
    r = ROLE[s]
    bl = sorted(D.bits(z1) + D.bits(o0))
    return dict(utc=utc.strftime('%Y-%m-%d %H:%M'), days_since_written=round((utc - written).total_seconds() / 86400, 3),
                room_c=room, chip_c=chip, method=method, slot=s, address=f'{BASE + 256 * s:06X}', role=r,
                kind=D.kind(r), use='unused' if r >= 28 else 'keep' if r & 1 else 'test', cycles=cnt[r] if r < 28 else 0,
                wrong=len(bl), zero_read_as_1=D.ones(z1), one_read_as_0=D.ones(o0), bits=' '.join(map(str, bl)))


def sh(*a):
    return subprocess.run([PT, *a], capture_output=True, text=True)


def bootsel():
    if 'type:' not in sh('info', '-d').stdout:
        sh('reboot', '-f', '-u')
    for _ in range(25):
        time.sleep(1)
        if 'type:' in sh('info', '-d').stdout: return
    sys.exit('board did not come up in BOOTSEL mode')


def take(room, uid, reader, port):
    import serial
    exp, full = expected()
    keep, written, cnt = run_info(full)
    os.makedirs(os.path.join(OUT, 'raw'), exist_ok=True)
    bootsel()
    now = dt.datetime.now(dt.timezone.utc)
    stem = os.path.join(OUT, 'raw', now.strftime('%Y%m%d-%H%M'))
    if sh('save', '-r', f'{0x10000000 + BASE:x}', '10200000', stem + '-bootrom.bin').returncode:
        sys.exit('picotool save failed')
    if sh('load', '-x', reader).returncode:
        sys.exit('could not load flash_read')
    for _ in range(20):
        time.sleep(1)
        if os.path.exists(port): break
    time.sleep(1)
    s = serial.Serial(port, 115200, timeout=60)
    s.reset_input_buffer(); s.write(b'READ\n')
    lines = []
    while True:
        l = s.readline().decode().strip()
        if not l: sys.exit('no reply from flash_read')
        lines.append(l)
        if l == 'END': break
    if not lines[0].upper().startswith('ID 681015 ' + uid.upper()): sys.exit('wrong board or chip: ' + lines[0])
    lines[0] = 'ID 681015 (board ID checked)'                  # the board's serial is not kept in the record
    open(stem + '-reads.txt', 'w').write('\n'.join(lines) + '\n')
    chip = D_c(int(lines[-2].split()[1]))
    boot = open(stem + '-bootrom.bin', 'rb').read()
    rows = []
    for s_ in range(32):
        e = exp[s_]
        p = boot[256 * s_:256 * s_ + 256]
        rows.append(row(now, written, room, chip, 'boot ROM, 1 read', s_, *compare(e, p, p), cnt))
    for l in lines:
        if l.startswith('P '):
            _, s_, div, a, o = l.split()
            s_ = int(s_)
            rows.append(row(now, written, room, chip, f'500 reads, divider {div}', s_,
                            *compare(exp[s_], bytes.fromhex(a), bytes.fromhex(o)), cnt))
    write(rows)
    print(f'reading {now:%Y-%m-%d %H:%M} UTC, {rows[0]["days_since_written"]} days after writing, chip {chip} C: '
          f'{sum(r["wrong"] for r in rows)} wrong bits in all')


def D_c(raw): return round(27 - (raw * 3.3 / 4096 - 0.706) / 0.001721, 1)


def write(new):
    path = os.path.join(OUT, 'readings.csv')
    old = list(csv.DictReader(open(path))) if os.path.exists(path) else []
    if not old:                                            # the firmware's own reading as it finished
        exp, full = expected()
        keep, written, cnt = run_info(full)
        for r in range(28):
            s = D.slot_of(r)
            z1, o0 = compare(exp[s], bytes(255 for _ in range(256)), bytes(256))
            m = keep['img'][r]                             # bits wrong in any of 500 reads, divider 16
            z1 = bytes(x & ~e & 255 for x, e in zip(m, exp[s])); o0 = bytes(x & e for x, e in zip(m, exp[s]))
            old.append(row(written, written, '', D_c(keep['temp']), '500 reads, divider 16 (firmware)', s, z1, o0, cnt))
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, FIELDS); w.writeheader(); w.writerows(old + new)
    report()


def report():
    R = list(csv.DictReader(open(os.path.join(OUT, 'readings.csv'))))
    dates = list(dict.fromkeys(r['utc'] for r in R))
    pages = sorted({(int(r['role']), int(r['slot'])) for r in R})
    info = {int(r['role']): r for r in R}
    def cell(d, role, method):
        x = [r for r in R if r['utc'] == d and int(r['role']) == role and r['method'].startswith(method)]
        return '–' if not x else max(int(r['wrong']) for r in x)
    head = {d: next(r for r in R if r['utc'] == d) for d in dates}
    L = ['# Storage checks of the worn flash pages', '',
         'This file records how well the worn pages of the test board hold their data over time; it is '
         'regenerated by `host/retention.py` from `readings.csv`, which holds every bit position.', '',
         '## Readings', '', 'Each reading is listed with its time and temperatures.', '',
         '| Reading (UTC) | Days since written | Room °C, average since previous reading | Chip °C at reading | Methods |', '|---|---|---|---|---|']
    for d in dates:
        h = head[d]; ms = sorted({r['method'] for r in R if r['utc'] == d})
        L.append(f"| {d} | {h['days_since_written']} | {h['room_c'] or '–'} | {h['chip_c']} | {'; '.join(ms)} |")
    L += ['', '## Wrong bits by page', '',
          'Each cell gives the bits that read wrong at least once in that reading, taking the worst of the methods used '
          '(boot ROM read, and 500 reads at each of three clock speeds); `readings.csv` separates them.', '',
          '| Address | Use | Group | Cycles | ' + ' | '.join(d[5:] for d in dates) + ' |',
          '|---|---|---|---|' + '---|' * len(dates)]
    for role, s in sorted(pages, key=lambda p: (p[0] >= 28, p[0])):
        i = info[role]
        L.append(f"| {i['address']} | {i['use']} | {i['kind']} | {i['cycles']} | "
                 + ' | '.join(str(cell(d, role, '')) for d in dates) + ' |')
    L += ['', '## Taking a reading', '',
          'A reading needs only USB and takes about a minute; it changes nothing in the flash.', '',
          '```', 'host/retention.py --board <flash id> --room 17', '```', '',
          'Give the average room temperature since the previous reading: storage temperature is what governs fading.', '',
          'Planned readings: a day, a week, and 1, 3, 6 and 12 months after the run ended (12 December 2026). '
          'Never load anything else onto this board: any write would refresh the pages being watched.', '']
    open(os.path.join(OUT, 'RETENTION.md'), 'w').write('\n'.join(L))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--room', type=float, help='average room temperature since the previous reading, degC')
    ap.add_argument('--rebuild', action='store_true')
    ap.add_argument('--board', default=os.environ.get('FLASH_WEAR_BOARD'), help='flash ID of the test board')
    ap.add_argument('--reader', default=os.path.join(ROOT, 'build', 'flash_read.uf2'))
    ap.add_argument('--port', default='/dev/ttyACM0')
    a = ap.parse_args()
    if a.rebuild: report()
    else:
        if not a.board: sys.exit('give --board (the flash ID) or set FLASH_WEAR_BOARD')
        take(a.room if a.room is not None else '', a.board, a.reader, a.port)
