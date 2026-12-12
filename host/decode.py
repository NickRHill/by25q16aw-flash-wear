#!/usr/bin/env python3
"""Decode a flash_wear results dump into CSV files.

  picotool save -r 10080000 10180000 dump.bin      (board in BOOTSEL mode)
  host/decode.py dump.bin OUTDIR

Writes checks.csv (one row per measurement point), progress.csv, events.csv (every wrong bit),
keep.csv (the state of every page at the end) and bits.csv (each measured bit's history and when it
flipped, for maps). Prints a summary and exits 1 if any record is damaged.
"""
import csv, os, struct, sys, zlib

PAGE, MAGIC = 256, 0x31525746
TYPES = {1: 'start', 2: 'progress', 3: 'check', 4: 'events', 5: 'resume', 6: 'keep', 7: 'done'}
WHAT = {1: 'not erased by erase command', 2: '0 became 1', 3: '1 became 0', 4: 'healed',
        5: 'second erase command cured it', 6: 'second erase command failed'}
M = 0xFFFFFFFF
FOUR = [0x0F, 0x33, 0x55, 0x69, 0x96, 0xAA, 0xCC, 0xF0]
LV = [0, 8, 1, 7, 2, 6, 3, 5, 5, 3, 6, 2, 7, 1, 8, 0]


# ---- the firmware's formulas (src/flash_wear.c)
def hash32(x):
    x &= M; x ^= x >> 16; x = x * 0x7FEB352D & M; x ^= x >> 15; x = x * 0x846CA68B & M; return x ^ x >> 16

def fixed_pattern(role):
    inv = 0xFF if role & 1 else 0
    return bytes(FOUR[hash32(i + 1000 * (role >> 1)) & 7] ^ inv for i in range(PAGE))

def keep_pattern(slot):
    return bytes(FOUR[hash32(i + 1000 * slot + 500000) & 7] for i in range(PAGE))

def record(q, f, k):
    v = 0
    for b in range(16):
        h = hash32(b + 16 * k + 2048 * q + 900000)
        if not ((f * ((h & 6) | 1) + (h >> 8)) & 7) < LV[(b + k + 5 * q) & 15]:
            v |= 1 << b
    return bytes((v & 255, v >> 8))

def slot_of(role): return (role * 13 + 5) & 31

def kind(r):
    return ('control' if r < 4 else 'conv' if r < 12 else 'append' if r < 20 else 'log' if r < 24
            else 'rest-conv' if r < 26 else 'rest-append' if r < 28 else 'spare')


def history(role, bit, n):
    """Cycles a bit has had after n cycles (log pages: n fills), from the formulas.
    Returns (hidden 0>1>0, hidden 1>1>1, erase command 0>1, erase command 1>1). Checks not included."""
    k = kind(role)
    if k in ('conv', 'rest-conv'):           # the page write after 81h also erases, but the page is blank then
        z = not fixed_pattern(role)[bit >> 3] >> (bit & 7) & 1
        return (0, n, n, 0) if z else (0, n, 0, n)
    if k in ('append', 'rest-append'):
        z = not fixed_pattern(role)[bit >> 3] >> (bit & 7) & 1
        return (n, 0, 0, 0) if z else (0, n, 0, 0)
    if k == 'log':
        q = role - 20
        i = bit >> 4
        rec, b = (127 - i if q >= 2 else i), bit & 15
        lv = LV[(b + rec + 5 * q) & 15]      # this bit is 0 in lv of every 8 fills
        zeros = n * lv // 8                  # exact when n is a multiple of 8
        after = 127 - rec                    # writes to the page after this record
        return (zeros * after, n * 128 - zeros * after, zeros, n - zeros)
    return (0, 0, 0, 0)


def ones(b): return int.from_bytes(b, 'little').bit_count()
def xor(a, b): return bytes(x ^ y for x, y in zip(a, b))
def bits(b): return [i * 8 + j for i, v in enumerate(b) if v for j in range(8) if v >> j & 1]


def records(d):
    for a in range(0, len(d), PAGE):
        t = d[a:a + PAGE]
        if struct.unpack_from('<I', t)[0] != MAGIC or zlib.crc32(t[:252]) != struct.unpack_from('<I', t, 252)[0]:
            continue
        _, run, seq, ts, rnd, typ, nimg, temp, vsys, role, slot, info = struct.unpack_from('<5I2B5H', t)
        img = [d[a - j * PAGE:a - j * PAGE + PAGE] for j in range(nimg, 0, -1)]
        ok = zlib.crc32(b''.join(img)) == struct.unpack_from('<I', t, 248)[0] if nimg else True
        yield dict(run=run, seq=seq, t=ts, round=rnd, type=TYPES.get(typ, typ), img=img, temp=temp, vsys=vsys,
                   role=role, slot=slot, info=info, pay=t[32:248], ok=ok, page=a // PAGE)


def main():
    if len(sys.argv) != 3: sys.exit(__doc__)
    d, out = open(sys.argv[1], 'rb').read(), sys.argv[2]
    os.makedirs(out, exist_ok=True)
    R = list(records(d))
    bad = sum(not r['ok'] for r in R)
    if not R: sys.exit('no records found')
    start = next(r for r in R if r['type'] == 'start')
    hcut = struct.unpack_from('<16H', start['pay']); ecut = struct.unpack_from('<12H', start['pay'], 32)
    unit, fills, rested, base = struct.unpack_from('<4I', start['pay'], 64)
    celsius = lambda raw: round(27 - (raw * 3.3 / 4096 - 0.706) / 0.001721, 1)
    files = {}
    def w(name, head):
        f = open(os.path.join(out, name), 'w', newline=''); files[name] = f
        c = csv.writer(f); c.writerow(head); return c

    cc = w('checks.csv', ['role', 'kind', 'slot', 'check', 'cycles', 'hours', 'temp_c', 'measure', 'us', 'bits', 'of'])
    cb = w('bits.csv', ['role', 'kind', 'bit', 'cycles', 'hid_010', 'hid_111', 'cmd_01', 'cmd_11',
                        'hidden_flip_us', 'command_flip_us', 'overwrite_wrong'])
    checks = {}
    for r in R:
        if r['type'] == 'check' and r['ok']: checks[r['role'], r['info']] = r     # a repeat after a resume wins
    for (role, n), r in sorted(checks.items()):
        cyc = struct.unpack_from('<I', r['pay'])[0]; im = r['img']
        row = lambda m, us, b, of: cc.writerow([role, kind(role), r['slot'], n, cyc, round(r['t'] / 3600, 4),
                                                celsius(r['temp']), m, us, b, of])
        for u, p in zip(hcut, im): row('hidden erase: bits at 1' if u < 500 else 'write-back: bits at 1', u, ones(p[2:]), 2032)
        for u, p in zip(ecut, im[16:]): row('erase command: bits at 1', u, ones(p), 2048)
        aa, x55 = b'\xAA' * PAGE, b'\x55' * PAGE
        row('overwrite AA by 55: wrong', '', ones(xor(im[28], x55)), 2048)
        row('overwrite 55 by AA: wrong', '', ones(xor(im[29], aa)), 2048)
        row('after overwriting: wrong in 500 slow reads', '', ones(im[30]), 2048)
        row('after erase and write: wrong in 500 slow reads', '', ones(im[31]), 2048)
        wrong = xor(im[28], x55), xor(im[29], aa)
        hh = [(u, p) for u, p in zip(hcut, im) if u < 500]
        for bit in range(2048):
            i, m = bit >> 3, 1 << (bit & 7)
            hf = next((u for u, p in hh if p[i] & m), '') if i >= 2 else ''
            ef = next((u for u, p in zip(ecut, im[16:]) if p[i] & m), '')
            cb.writerow([role, kind(role), bit, cyc, *history(role, bit, cyc), hf, ef, sum(bool(x[i] & m) for x in wrong)])

    cp = w('progress.csv', ['hours', 'round', 'temp_c', 'vsys_mv', 'write_min_us', 'write_max_us', 'erase_min_us',
                            'erase_max_us', 'resumes', 'events'] + [f'cycles_{r}_{kind(r)}' for r in range(4, 28)]
                           + [f'wrong_{r}' for r in range(4, 28)])
    for r in R:
        if r['type'] != 'progress' or not r['ok']: continue
        s = r['img'][0]
        cnt, errs = struct.unpack_from('<32I', s), struct.unpack_from('<32H', s, 160)
        rnd, _, b0, b1, e0, e1 = struct.unpack_from('<6I', s, 224); res, ev = struct.unpack_from('<2H', s, 248)
        none = lambda v: '' if v == M else v
        cp.writerow([round(r['t'] / 3600, 4), rnd, celsius(r['temp']), r['vsys'] * 3300 * 3 // 4096, none(b0), b1, none(e0),
                     e1, res, ev, *cnt[4:28], *errs[4:28]])
        last = cnt

    ce = w('events.csv', ['role', 'kind', 'cycles', 'hours', 'bit', 'what', 'record_just_written', 'rewrites_since_bit_written',
                          'wrong_in_3_rereads', 'in_bytes_sent'])
    nev = 0
    for r in R:
        if r['type'] != 'events' or not r['ok']: continue
        for j in range(r['info']):
            cnt, bit, role, what, k, age, rr, sent, t = struct.unpack_from('<IH6BI', r['img'][0], 16 * j)
            ce.writerow([role, kind(role), cnt, round(t / 3600, 4), bit, WHAT[what], '' if k == 255 else k,
                         '' if age == 255 else age, rr, sent]); nev += 1
    ck = w('keep.csv', ['role', 'kind', 'slot', 'address', 'use', 'cycles', 'checks', 'pattern_hex', 'wrong_in_500_slow_reads'])
    for r in R:
        if r['type'] == 'keep' and r['ok']:
            for role in range(28):
                s = slot_of(role)
                n = max([c for (q, c) in checks if q == role], default=-1) + 1
                ck.writerow([role, kind(role), s, f'{base + s * PAGE:06X}', 'keep' if role & 1 else 'test', last[role], n,
                             keep_pattern(s).hex(), ones(r['img'][role])])
    for f in files.values(): f.close()

    done = any(r['type'] == 'done' for r in R)
    from collections import Counter
    print(f"{'finished' if done else 'NOT finished'}; unit {unit}, {fills} fills; {R[-1]['t'] / 3600:.2f} h; records "
          + ', '.join(f'{n} {t}' for t, n in Counter(r['type'] for r in R).items())
          + f'; {bad} damaged; {nev} error events; {R[-1]["page"] + 1} of 4096 result pages used')
    for r in R:
        if r['type'] == 'resume': print(f"  resumed at {r['t'] / 3600:.3f} h, round {r['round']}, after {'a watchdog or software reset' if r['info'] else 'a power interruption'}")
    sys.exit(bad != 0)


if __name__ == '__main__':
    main()
