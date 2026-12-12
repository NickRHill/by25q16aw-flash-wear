#!/usr/bin/env python3
"""Draw the figures for README.md from host/analyse.py's output.

  host/charts.py [results/main/flash-2026-12-12.bin.gz] [results/main/analysis]
"""
import csv, json, os, sys
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analyse as A

INK, INK2, GRID, AXIS = '#191919', '#666666', '#e7e7e7', '#c2c2c2'
MEAS = '#6a4ce2'                                 # the write's erase step as a measure (figures 4 and 5)
COL = {'conv': '#257de0', 'append': '#f47230', 'log': '#00b894', 'control': '#9c9c9c'}
MARK = {'conv': 'o', 'append': 's', 'log': '^', 'control': 'D'}
NAME = {'conv': 'full cycle (erase command + write)', 'append': 'append (write only)', 'log': 'log (128 appends, then erase command)'}
RAMP = ['#84b9f3', '#519ced', '#257de0', '#1b64be', '#0f4a96']
plt.rcParams.update({'font.family': 'DejaVu Sans', 'font.size': 10, 'axes.edgecolor': AXIS, 'axes.labelcolor': INK2,
                     'xtick.color': INK2, 'ytick.color': INK2, 'axes.grid': True, 'grid.color': GRID, 'grid.linewidth': 0.6,
                     'axes.spines.top': False, 'axes.spines.right': False, 'axes.titlecolor': INK, 'axes.titlesize': 11,
                     'axes.titleweight': 'bold', 'axes.titlelocation': 'left', 'legend.frameon': False, 'savefig.dpi': 160})


def writes(r):
    n = int(r['cycles'])
    return 128 * n if r['kind'] == 'log' else n


def save(fig, out, name):
    fig.savefig(os.path.join(out, name), bbox_inches='tight', facecolor='white'); plt.close(fig)


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else 'results/main/flash-2026-12-12.bin.gz'
    out = sys.argv[2] if len(sys.argv) > 2 else 'results/main/analysis'
    S = json.load(open(os.path.join(out, 'summary.json')))
    rows = list(csv.DictReader(open(os.path.join(out, 'pages.csv'))))
    groups = list(csv.DictReader(open(os.path.join(out, 'groups.csv'))))
    sp = S['between_pages']['sd']
    pm = S['page_model']

    # 1. How the measurement works: fraction of bits erased against delay, one page as it wore
    R, hcut, ecut, checks = A.load(src)
    fig, ax = plt.subplots(figsize=(7, 3.8))
    for col, n in zip(RAMP, (0, 1, 3, 5, 7)):
        r = checks[10, n]
        M = A.bitmat(r['img'][:12])[A.SKIP:]
        cyc = int.from_bytes(r['pay'][:4], 'little')
        f = M.mean(0) * 100
        ax.plot(hcut[:12], f, color=col, lw=2, marker='o', ms=4, label=f'{cyc:,} cycles' if cyc else 'fresh')
    ax.legend(loc='lower right', fontsize=9, title='full cycles', title_fontsize=9)
    ax.axhline(50, color=AXIS, lw=1, ls=':')
    ax.set_xlim(150, 440); ax.set_ylim(-2, 102)
    ax.set_xlabel('time after the write command (µs), when it was stopped by a reset')
    ax.set_ylabel('bits already erased (%)')
    ax.set_title('The write\'s erase step slows down as the page wears')
    ax.text(0, -0.25, 'One full-cycle page, measured at five points in its life. Page starts all 0; a 2-byte write is cut short and the page read back.',
            transform=ax.transAxes, color=INK2, fontsize=8.5)
    save(fig, out, 'fig1_method.png')

    # 2. Wear against writes, median and slowest 1%, with the page model
    fig, axs = plt.subplots(1, 2, figsize=(10, 4.2), sharey=True)
    for ax, m, title in ((axs[0], 'dw50', 'Half of the bits'), (axs[1], 'dw99', 'Slowest 1% of the bits')):
        for kind in ('conv', 'append', 'log'):
            pts = [r for r in rows if r['kind'] == kind and int(r['check']) > 0]
            x = np.array([writes(r) for r in pts]); y = np.array([float(r[m]) for r in pts])
            e = 1.96 * np.hypot([float(r[m + '_se']) for r in pts], sp)
            ax.errorbar(x, y, e, fmt=MARK[kind], color=COL[kind], ms=6, mec='white', mew=1, elinewidth=1, capsize=0, label=NAME[kind])
            if m == 'dw50':
                xx = np.logspace(np.log10(x.min()) - 0.1, np.log10(x.max()) + 0.05, 60)
                ev = {'conv': xx * (1 + pm['w']), 'append': xx, 'log': xx + pm['w'] * xx / 128}[kind]
                ax.plot(xx, pm['A'] * ev ** pm['p'], color=COL[kind], lw=1.5, ls='--', alpha=0.8)
        ctl = [r for r in rows if r['kind'] == 'control' and int(r['check']) > 0]
        ax.scatter([300] * len(ctl), [float(r[m]) for r in ctl], marker=MARK['control'], color=COL['control'], s=22, label='control pages, not cycled', zorder=3)
        ax.axhline(0, color=AXIS, lw=1)
        ax.set_xscale('log'); ax.set_xlabel('writes to the page')
        ax.set_title(title)
    axs[0].set_ylabel('extra delay before bits are erased (µs)')
    axs[0].legend(loc='upper left', fontsize=8.5)
    axs[0].text(0, -0.22, 'Corrected for temperature and the first-measurement offset. Bars: 95% range. Dashed: model in which an erase command '
                f'does {pm["w"]:.1f} times the wear of a write.', transform=axs[0].transAxes, color=INK2, fontsize=8.5)
    save(fig, out, 'fig2_wear.png')

    # 3. Overwrite failures
    fig, ax = plt.subplots(figsize=(7, 3.8))
    for kind in ('conv', 'append', 'log'):
        pts = [r for r in rows if r['kind'] == kind and int(r['check']) > 0]
        x = np.array([writes(r) for r in pts]); k = np.array([int(r['overwrite_wrong']) for r in pts])
        lo = np.array([float(r['ci_lo']) for r in pts]); hi = np.array([float(r['ci_hi']) for r in pts])
        y = np.where(k > 0, k, 0.3)
        ax.errorbar(x[k > 0], y[k > 0], [y[k > 0] - np.maximum(lo[k > 0], 0.3), hi[k > 0] - y[k > 0]], fmt=MARK[kind], color=COL[kind],
                    ms=6, mec='white', mew=1, elinewidth=1, label=NAME[kind])
        ax.scatter(x[k == 0], y[k == 0], marker=MARK[kind], facecolors='white', edgecolors=COL[kind], s=34, zorder=3)
    ax.set_xscale('log'); ax.set_yscale('log'); ax.set_ylim(0.2, 400)
    ax.set_yticks([0.3, 1, 10, 100]); ax.set_yticklabels(['0', '1', '10', '100'])
    ax.set_xlabel('writes to the page'); ax.set_ylabel('bits that failed to change, of 4,096')
    ax.set_title('Overwriting without an erase command starts to fail')
    ax.legend(loc='upper left', fontsize=8.5)
    ax.text(0, -0.25, 'AA written over 55, then 55 over AA. Every failure was a bit that stayed 0. Hollow: none. Bars: 95% range.',
            transform=ax.transAxes, color=INK2, fontsize=8.5)
    save(fig, out, 'fig3_overwrite.png')

    # 4. Log pages: wear by record, both measures
    fig, axs = plt.subplots(1, 2, figsize=(10, 3.8), sharey=True)
    for ax, role, title in ((axs[0], '20', 'Log page filled forwards'), (axs[1], '22', 'Log page filled backwards')):
        g = [x for x in groups if x['role'] == role and x['cycles'] == '10000' and x['group'].startswith('records') and ',' not in x['group']]
        xs = np.arange(len(g)) * 16 + 7.5
        for key, col, mk, lab, dx in (('dw50', MEAS, '^', "write's erase step", -1.5), ('de50', INK2, 'o', 'erase command', 1.5)):
            ax.errorbar(xs + dx, [float(x[key]) for x in g], [1.96 * float(x[key + '_se']) for x in g], fmt=mk, color=col, ms=6, mec='white', mew=1,
                        elinewidth=1, label=lab)
        ax.set_title(title); ax.set_xlabel('record number (order written)'); ax.set_xticks([0, 32, 64, 96, 128])
        ax.axhline(0, color=AXIS, lw=1)
    axs[0].set_ylabel('extra delay, half the bits (µs)'); axs[0].legend(loc='lower left', fontsize=8.5)
    axs[0].text(0, -0.25, 'After 10,000 fills. Records written first are rewritten up to 127 times per fill; the last, never. Bars: 95% range.',
                transform=axs[0].transAxes, color=INK2, fontsize=8.5)
    save(fig, out, 'fig4_log_records.png')

    # 5. Bit histories: the difference reverses with the measuring method
    pairs = [('full cycle, 1M', '10', '1000000', 'stored 0', 'stored 1'), ('append, 1M', '18', '1000000', 'stored 0', 'stored 1'),
             ('log forwards, 10k fills', '20', '10000', '0 in 8 of 8 fills', '0 in 0 of 8 fills'),
             ('log backwards, 10k fills', '22', '10000', '0 in 8 of 8 fills', '0 in 0 of 8 fills')]
    fig, ax = plt.subplots(figsize=(7, 3.4))
    for i, (lab, role, cyc, a, b) in enumerate(pairs):
        ga = next(x for x in groups if x['role'] == role and x['cycles'] == cyc and x['group'] == a)
        gb = next(x for x in groups if x['role'] == role and x['cycles'] == cyc and x['group'] == b)
        for key, col, mk, dy, name in (('dw50', MEAS, '^', 0.12, "measured by the write's erase step"), ('de50', INK2, 'o', -0.12, 'measured by the erase command')):
            d = float(ga[key]) - float(gb[key]); e = 1.96 * np.hypot(float(ga[key + '_se']), float(gb[key + '_se']))
            ax.errorbar(d, i + dy, xerr=e, fmt=mk, color=col, ms=7, mec='white', mew=1, elinewidth=1, label=name if i == 0 else None)
    ax.axvline(0, color=AXIS, lw=1)
    ax.set_yticks(range(len(pairs))); ax.set_yticklabels([p[0] for p in pairs]); ax.invert_yaxis(); ax.grid(axis='y', visible=False)
    ax.set_xlabel('bits often at 0, minus bits always at 1 (µs)')
    ax.set_title('Bit history: the measuring method changes the answer')
    ax.legend(loc='upper center', bbox_to_anchor=(0.4, -0.2), ncol=2, fontsize=8.5)
    save(fig, out, 'fig5_bit_history.png')
    print('figures written to', out)


if __name__ == '__main__':
    main()
