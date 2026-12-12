#!/usr/bin/env python3
"""Analyse the main run of flash_wear from its raw flash dump.

  host/analyse.py [results/main/flash-2026-12-12.bin.gz] [results/main/analysis]

Writes summary.json and CSV tables to the output folder; host/charts.py draws the figures from them.
Each step is described in README.md (Analysis method). The main measure is the delay, after a write
command or an erase command, at which a given fraction of a page's bits have been erased, read from the
cut operations of each check without assuming any distribution, with bootstrap uncertainty over bits.
"""
import csv, gzip, json, os, struct, sys
import numpy as np
from scipy.optimize import least_squares
from scipy.stats import chi2, norm

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import decode as D

RNG = np.random.default_rng(1)
BOOT = 300                                     # bootstrap resamples
SKIP = 16                                      # bits 0-15 (bytes 0-1) are the bytes sent by the cut write


def load(path):
    full = gzip.open(path).read()
    R = list(D.records(full[0x80000:0x180000]))
    bad = [r for r in R if not r['ok']]
    if bad: sys.exit(f'{len(bad)} damaged records')
    st = next(r for r in R if r['type'] == 'start')
    hcut = np.array(struct.unpack_from('<16H', st['pay']), float)
    ecut = np.array(struct.unpack_from('<12H', st['pay'], 32), float)
    checks = {}
    for r in R:
        if r['type'] == 'check': checks[r['role'], r['info']] = r      # a repeat after a resume replaces
    return R, hcut, ecut, checks


def bitmat(imgs):
    """images -> bits x images, 1 where the bit read 1"""
    a = np.frombuffer(b''.join(imgs), np.uint8).reshape(len(imgs), 256)
    return np.unpackbits(a, axis=1, bitorder='little').T


def celsius(raw): return 27 - (raw * 3.3 / 4096 - 0.706) / 0.001721


def quantile(M, t, q):
    """Delay at which a fraction q of the bits (rows of M) read 1, interpolated on a probit scale."""
    n = M.shape[0]
    f = (M.sum(0) + 0.5) / (n + 1)
    f = np.maximum.accumulate(f)               # a curve can only rise; cut operations are separate attempts
    z, zq = norm.ppf(f), norm.ppf(q)
    if zq <= z[0]: return t[0]
    if zq > z[-1]: return np.nan               # beyond the last cut point
    j = np.searchsorted(z, zq)
    if z[j] == z[j - 1]: return t[j]
    return t[j - 1] + (t[j] - t[j - 1]) * (zq - z[j - 1]) / (z[j] - z[j - 1])


def qboot(M, t, q):
    v = quantile(M, t, q)
    if M.shape[0] < 2: return v, np.nan
    b = [quantile(M[RNG.integers(0, M.shape[0], M.shape[0])], t, q) for _ in range(BOOT)]
    return v, float(np.nanstd(b))


def poisson_ci(k):
    lo = 0 if k == 0 else chi2.ppf(0.025, 2 * k) / 2
    return lo, chi2.ppf(0.975, 2 * k + 2) / 2


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else 'results/main/flash-2026-12-12.bin.gz'
    out = sys.argv[2] if len(sys.argv) > 2 else 'results/main/analysis'
    os.makedirs(out, exist_ok=True)
    R, hcut, ecut, checks = load(src)
    HT = hcut[:12]                             # the write's erase step; 12-15 are the write-back
    S = {'cuts_write_us': HT.tolist(), 'cuts_erase_command_us': ecut.tolist()}
    page = {}                                  # (role, n) -> measurements
    for (role, n), r in sorted(checks.items()):
        im = r['img']
        Hm = bitmat(im[:12])[SKIP:]
        Em = bitmat(im[16:28])
        cyc = struct.unpack_from('<I', r['pay'])[0]
        aa, x55 = np.unpackbits(np.frombuffer(im[28], np.uint8), bitorder='little'), np.unpackbits(np.frombuffer(im[29], np.uint8), bitorder='little')
        want55 = np.unpackbits(np.frombuffer(b'\x55' * 256, np.uint8), bitorder='little'); wantaa = 1 - want55
        page[role, n] = dict(role=role, kind=D.kind(role), check=n, cycles=cyc, temp=celsius(r['temp']), H=Hm, E=Em,
                             stay0=int(((want55 == 1) & (aa == 0)).sum() + ((wantaa == 1) & (x55 == 0)).sum()),
                             stay1=int(((want55 == 0) & (aa == 1)).sum() + ((wantaa == 0) & (x55 == 1)).sum()),
                             fail_bits=np.where(((want55 == 1) & (aa == 0)) | ((wantaa == 1) & (x55 == 0)))[0],
                             slow1=D.ones(im[30]), slow2=D.ones(im[31]))
        p = page[role, n]
        for name, M, t in (('w', Hm, HT), ('e', Em, ecut)):
            p[name + '50'], p[name + '50_se'] = qboot(M, t, 0.5)
            p[name + '99'], p[name + '99_se'] = qboot(M, t, 0.99)

    # ---- 1. Noise: control pages, measured 8 times each without cycling
    ctl = [page[k] for k in sorted(page) if k[0] in (0, 2)]
    X = np.array([[p['role'] == 0, p['role'] == 2, p['check'] > 0, p['temp'] - 18] for p in ctl], float)
    gauge = {}
    for m in ('w50', 'w99', 'e50', 'e99'):
        y = np.array([p[m] for p in ctl])
        beta, res, *_ = np.linalg.lstsq(X, y, rcond=None)
        r_ = y - X @ beta
        s = float(np.sqrt((r_ ** 2).sum() / (len(y) - X.shape[1])))
        cov = s ** 2 * np.linalg.inv(X.T @ X)
        gauge[m] = dict(first_offset=beta[2], first_offset_se=np.sqrt(cov[2, 2]), per_degC=beta[3],
                        per_degC_se=np.sqrt(cov[3, 3]), residual_sd=s,
                        raw_sd_after_first=float(np.mean([np.std([p[m] for p in ctl if p['role'] == q and p['check'] > 0], ddof=1) for q in (0, 2)])))
    S['gauge'] = gauge
    # how often a single bit's flip point moves between two measurements of an untouched page
    moves = []
    for q in (0, 2):
        idx = np.array([page[q, n]['H'].argmax(1) for n in range(1, 8)])            # first cut seen as 1
        ok = np.array([page[q, n]['H'].any(1) for n in range(1, 8)]).all(0)
        d = np.abs(np.diff(idx[:, ok], axis=0))
        moves.append([(d == 0).mean(), (d == 1).mean(), (d >= 2).mean()])
    S['bit_repeat'] = dict(zip(('same_interval', 'one_interval', 'two_or_more'), np.mean(moves, 0).round(3).tolist()))

    # ---- 2. Corrections: shift = value(n) - value(0) - first-measurement offset - temperature term
    def shift(p, m, fresh):
        g = gauge[m]
        v = p[m] - fresh[m] - (g['first_offset'] if p['check'] > 0 else 0) - g['per_degC'] * (p['temp'] - fresh['temp'])
        se = np.sqrt(p[m + '_se'] ** 2 + fresh[m + '_se'] ** 2 + 2 * g['residual_sd'] ** 2)
        return v, se
    rows = []
    for (role, n), p in sorted(page.items()):
        f = page[role, 0]
        row = dict(role=role, kind=p['kind'], use='test', check=n, cycles=p['cycles'], temp_c=round(p['temp'], 1))
        for m in ('w50', 'w99', 'e50', 'e99'):
            row[m] = round(p[m], 1); v, se = shift(p, m, f)
            row['d' + m] = round(v, 1); row['d' + m + '_se'] = round(se, 1)
        lo, hi = poisson_ci(p['stay0'] + p['stay1'])
        row.update(overwrite_wrong=p['stay0'] + p['stay1'], stayed_0=p['stay0'], stayed_1=p['stay1'],
                   ci_lo=round(lo, 2), ci_hi=round(hi, 2), slow_wrong_after_overwrite=p['slow1'], slow_wrong_after_erase=p['slow2'])
        rows.append(row)
    with open(os.path.join(out, 'pages.csv'), 'w', newline='') as fh:
        w = csv.DictWriter(fh, rows[0].keys()); w.writeheader(); w.writerows(rows)
    by = {(r['role'], r['check']): r for r in rows}

    # between-page spread: different pages measured at the same count (ladder pages against the top page)
    pairs = []
    for top, lower in ((10, (4, 6, 8)), (18, (12, 14, 16))):
        for low in lower:
            a = by[low, 1]
            b = next(r for r in rows if r['role'] == top and r['cycles'] == a['cycles'])
            pairs.append(dict(top=top, other=low, cycles=a['cycles'], top_dw50=b['dw50'], other_dw50=a['dw50'], diff=round(a['dw50'] - b['dw50'], 1)))
    S['between_pages'] = dict(pairs=pairs, sd=float(np.sqrt(np.mean([p_['diff'] ** 2 for p_ in pairs]) / 2)))

    # ---- 3. Overwrite failures and whether the slowest bits are the ones that fail
    fresh = [p for p in page.values() if p['check'] == 0]
    S['overwrite_fresh'] = dict(wrong=sum(p['stay0'] + p['stay1'] for p in fresh), bits=4096 * len(fresh))
    S['overwrite_direction'] = dict(stayed_0=sum(p['stay0'] for p in page.values()), stayed_1=sum(p['stay1'] for p in page.values()))
    pct = []
    for p in page.values():
        for b in p['fail_bits']:
            if b < SKIP: continue
            order = np.where(p['H'].any(1), p['H'].argmax(1), 99)                    # first cut seen erased
            pct.append(float((order < order[b - SKIP]).mean() + 0.5 * (order == order[b - SKIP]).mean()))
    S['gauge_check'] = dict(failing_bits=len(pct), median_percentile=float(np.median(pct)) if pct else None,
                            share_in_slowest_10pc=float(np.mean(np.array(pct) >= 0.9)) if pct else None)

    # ---- 4a. Wear curves: shift = A * N**p for full cycles and appends, all pages pooled
    def powfit(pts):
        N = np.array([x[0] for x in pts], float); y = np.array([x[1] for x in pts]); s = np.array([x[2] for x in pts])
        f = least_squares(lambda q: (q[0] * N ** q[1] - y) / s, [0.5, 0.3], bounds=([0, 0], [np.inf, 2]))
        J = f.jac; cov = np.linalg.pinv(J.T @ J) * max(1, (f.fun ** 2).sum() / max(1, len(y) - 2))
        return f.x, cov, float(np.sqrt((f.fun ** 2).mean()))
    sp = S['between_pages']['sd']
    curves = {}
    for kind in ('conv', 'append'):
        pts = [(r['cycles'], r['dw50'], np.hypot(r['dw50_se'], sp)) for r in rows if r['kind'] == kind and r['check'] > 0]
        q, cov, rms = powfit(pts)
        curves[kind] = dict(A=q[0], p=q[1], cov=cov.tolist(), rms_z=rms, points=len(pts))
    # appends equivalent to one full cycle: append(N) = conv(N / k)  ->  k = (A_c / A_a) ** (-1 / p_c) * N ** (1 - p_a / p_c)
    def equiv(N, qa, qc):
        return (qa[0] * N ** qa[1] / qc[0]) ** (1 / qc[1])                         # full cycles with the same wear
    draws = []
    ca, cc = curves['append'], curves['conv']
    for _ in range(4000):
        qa = RNG.multivariate_normal([ca['A'], ca['p']], ca['cov']); qc = RNG.multivariate_normal([cc['A'], cc['p']], cc['cov'])
        if min(qa[0], qc[0], qa[1], qc[1]) <= 0: continue
        draws.append([N / equiv(N, qa, qc) for N in (1e4, 1e5, 1e6)])
    draws = np.array(draws)
    S['curves'] = curves
    S['appends_per_full_cycle'] = {str(int(N)): dict(estimate=float(N / equiv(N, [ca['A'], ca['p']], [cc['A'], cc['p']])),
                                                    lo=float(np.percentile(draws[:, i], 2.5)), hi=float(np.percentile(draws[:, i], 97.5)))
                                   for i, N in enumerate((1e4, 1e5, 1e6))}

    # ---- 4b. Groups of bits with different histories, within pages
    groups = []
    def add(role, n, label, sel, extra):
        p, f = page[role, n], page[role, 0]
        sel = np.asarray(sel)
        m = {}
        for which, t in (('H', HT), ('E', ecut)):
            Ms, Mf = p[which][sel], f[which][sel]
            v, se = qboot(Ms, t, 0.5); v0, se0 = qboot(Mf, t, 0.5)
            g = gauge['w50' if which == 'H' else 'e50']
            m[which] = (v - v0 - g['first_offset'] - g['per_degC'] * (p['temp'] - f['temp']), np.hypot(se, se0))
        hist = np.array([D.history(role, int(b) + (SKIP if True else 0), p['cycles']) for b in sel + 0])
        groups.append(dict(role=role, kind=p['kind'], check=n, cycles=p['cycles'], group=label, bits=len(sel),
                           dw50=round(m['H'][0], 2), dw50_se=round(m['H'][1], 2), de50=round(m['E'][0], 2), de50_se=round(m['E'][1], 2),
                           write_erase_on_0=int(hist[:, 0].mean()), write_erase_on_1=int(hist[:, 1].mean()),
                           erase_cmd_on_0=int(hist[:, 2].mean()), erase_cmd_on_1=int(hist[:, 3].mean()), **extra))
    for role in (4, 6, 8, 10, 12, 14, 16, 18, 24, 26):
        pat = np.unpackbits(np.frombuffer(D.fixed_pattern(role), np.uint8), bitorder='little')[SKIP:]
        for n in sorted(k[1] for k in page if k[0] == role and k[1] > 0):
            add(role, n, 'stored 0', np.where(pat == 0)[0], {})
            add(role, n, 'stored 1', np.where(pat == 1)[0], {})
    lvs = sorted(set(D.LV))
    for role in (20, 22):
        q = role - 20
        bit = np.arange(SKIP, 2048)
        rec = np.where(q >= 2, 127 - bit // 16, bit // 16)
        lv = np.array([D.LV[(b % 16 + r + 5 * q) & 15] for b, r in zip(bit, rec)])
        for n in sorted(k[1] for k in page if k[0] == role and k[1] > 0):
            for g in range(8):
                add(role, n, f'records {16 * g}-{16 * g + 15}', np.where(rec // 16 == g)[0], dict(records=g, zero_fills=''))
            for v in lvs:
                add(role, n, f'0 in {v} of 8 fills', np.where(lv == v)[0], dict(records='', zero_fills=v))
            if n == max(k[1] for k in page if k[0] == role):
                for g in range(4):
                    for v in lvs:
                        add(role, n, f'records {32 * g}-{32 * g + 31}, 0 in {v} of 8', np.where((rec // 32 == g) & (lv == v))[0],
                            dict(records=f'{32 * g}-{32 * g + 31}', zero_fills=v, cell=1))
    keys = sorted({k for g in groups for k in g})
    with open(os.path.join(out, 'groups.csv'), 'w', newline='') as fh:
        w = csv.DictWriter(fh, keys); w.writeheader(); w.writerows(groups)

    # ---- 4c. Page model: wear = A * (writes + w * erase commands) ** p, over conv, append and log pages.
    # Every write includes an erase step; a full cycle is one erase command and one write.
    def events(r):
        N = r['cycles']
        return {'conv': (N, N), 'append': (N, 0), 'log': (128 * N, N)}[r['kind']]
    pts = [r for r in rows if r['kind'] in ('conv', 'append', 'log') and r['check'] > 0]
    def pres(q):
        return [(q[0] * (events(r)[0] + np.exp(q[2]) * events(r)[1]) ** q[1] - r['dw50']) / np.hypot(r['dw50_se'], sp) for r in pts]
    f = least_squares(pres, [0.05, 0.45, 1.0], bounds=([0, 0, -9], [np.inf, 2, 9]))
    chi = (np.array(pres(f.x)) ** 2).sum()
    prof = []                                   # profile likelihood for w: chi2 rises by 3.84 at the 95% limits
    for lw in np.linspace(-4, 6, 201):
        g = least_squares(lambda q: pres([q[0], q[1], lw]), f.x[:2], bounds=([0, 0], [np.inf, 2]))
        prof.append((lw, (np.array(g.fun) ** 2).sum()))
    inside = [np.exp(lw) for lw, c in prof if c <= chi + 3.84]
    pred = {r['role']: round(f.x[0] * (events(r)[0] + np.exp(f.x[2]) * events(r)[1]) ** f.x[1], 1) for r in pts if r['kind'] == 'log' and r['cycles'] == 10000}
    S['page_model'] = dict(A=f.x[0], p=f.x[1], w=float(np.exp(f.x[2])), w_lo=min(inside), w_hi=max(inside), points=len(pts),
                           rms_z=float(np.sqrt(chi / len(pts))), log_pages_predicted=pred,
                           log_pages_measured={r['role']: r['dw50'] for r in pts if r['kind'] == 'log' and r['cycles'] == 10000},
                           residuals={f"{r['kind']} {r['role']} {r['cycles']}": round(float(z), 1) for r, z in zip(pts, pres(f.x))})

    # ---- 4c'. The same idea per bit (kept for the record; its group differences depend on the measuring method): wear = A * E**p, E = sum of weighted events per bit
    fitset = [g for g in groups if g['kind'] in ('conv', 'append', 'log') and not g.get('cell') and g['bits'] >= 100]
    def model(q, g):
        E = (g['write_erase_on_0'] + np.exp(q[2]) * g['write_erase_on_1'] + np.exp(q[3]) * g['erase_cmd_on_0']
             + np.exp(q[4]) * g['erase_cmd_on_1'])
        return q[0] * E ** q[1]
    res_f = lambda q: [(model(q, g) - g['dw50']) / np.hypot(g['dw50_se'], sp) for g in fitset]
    f = least_squares(res_f, [0.5, 0.3, 0, 1, 1], bounds=([0, 0, -9, -9, -9], [np.inf, 2, 9, 12, 12]))
    resid = np.array(res_f(f.x))
    S['additive_model'] = dict(note='not a result: within-page group differences reverse between the two erase measures',
                               A=f.x[0], p=f.x[1], weight_write_erase_on_1=float(np.exp(f.x[2])),
                               weight_erase_cmd_on_0=float(np.exp(f.x[3])), weight_erase_cmd_on_1=float(np.exp(f.x[4])),
                               groups=len(fitset), rms_z=float(np.sqrt((resid ** 2).mean())),
                               worst=[dict(group=f"{g['kind']} {g['role']} {g['cycles']} {g['group']}", z=round(float(z), 1))
                                      for g, z in sorted(zip(fitset, resid), key=lambda x: -abs(x[1]))[:6]])

    # ---- 4d. Rested pages against the nearest unrested pages at 10,000 cycles
    S['rested'] = {}
    for rk, kind in (('rest-conv', 'conv'), ('rest-append', 'append')):
        r = next(x for x in rows if x['kind'] == rk and x['check'] > 0)
        c = curves[kind]
        S['rested'][rk] = dict(dw50=r['dw50'], se=float(np.hypot(r['dw50_se'], sp)), unrested_curve=c['A'] * 1e4 ** c['p'],
                               unrested_pages=[x['dw50'] for x in rows if x['kind'] == kind and x['cycles'] == 10000])
    # run conditions
    prog = [r for r in R if r['type'] == 'progress' and r['ok']]
    S['run'] = dict(hours=R[-1]['t'] / 3600, resumes=sum(r['type'] == 'resume' for r in R),
                    temp_c=[round(min(celsius(r['temp']) for r in prog), 1), round(max(celsius(r['temp']) for r in prog), 1)],
                    vsys_min_mv=min(r['vsys'] for r in prog) * 9900 // 4096, events=0 if not any(r['type'] == 'events' for r in R) else 'see events.csv')
    json.dump(S, open(os.path.join(out, 'summary.json'), 'w'), indent=1, default=float)
    print(json.dumps({k: S[k] for k in ('gauge', 'bit_repeat', 'between_pages', 'overwrite_fresh', 'overwrite_direction', 'gauge_check',
                                        'curves', 'appends_per_full_cycle', 'page_model', 'additive_model', 'rested', 'run')}, indent=1, default=lambda x: round(float(x), 3)))


if __name__ == '__main__':
    main()
