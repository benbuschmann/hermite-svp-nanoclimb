#!/usr/bin/env python3
"""Reproduce paper figures directly from telemetry.json."""
import datetime as dt
import json
import pathlib
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

ROOT = pathlib.Path(__file__).resolve().parent
FIG_DIR = ROOT / 'figures'
FIG_DIR.mkdir(parents=True, exist_ok=True)
data = json.loads((ROOT / 'telemetry.json').read_text())
subs = data['submissions']
dim_stats = {int(k): v for k, v in data['dim_stats'].items()}

plt.rcParams.update({
    'font.family': 'DejaVu Sans',
    'font.size': 9,
    'axes.spines.top': False,
    'axes.spines.right': False,
    'axes.grid': True,
    'grid.alpha': 0.25,
    'grid.linestyle': '--',
})

# ==========================================
# FIGURE 1: Two Controlled Interventions
# ==========================================
fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.6, 3.85), dpi=220)

t0 = dt.datetime(2026, 12, 25, 18, 36)
t_int = dt.datetime(2026, 12, 26, 18, 36)
t_end = dt.datetime(2026, 12, 28, 18, 30)

for dim, color, label in [(1024, '#1f5a8c', 'dim-1024'), (256, '#c25934', 'dim-256')]:
    pts = [
        s for s in subs
        if s['dim'] == dim and s['accepted']
        and dt.datetime.strptime(s['ts'], '%Y-%m-%d %H:%M:%S') >= t0
    ]
    pts.sort(key=lambda x: x['ts'])
    xs = [t0]
    ys = [0.0]
    cum = 0.0
    for s in pts:
        t = dt.datetime.strptime(s['ts'], '%Y-%m-%d %H:%M:%S')
        xs.append(t)
        ys.append(cum)
        cum += s['dhv_pct']
        xs.append(t)
        ys.append(cum)
    xs.append(t_end)
    ys.append(cum)
    ax1.plot(xs, ys, color=color, linewidth=2.2, label=f'{label} (+{cum:.2f}%)')

ax1.axvline(t_int, color='#222222', linestyle=':', linewidth=1.3)
ax1.annotate(
    'Cross-pollination\nTASK.md edit\n(Dec 26 18:36 UTC)',
    xy=(t_int, 5.2),
    xytext=(t_int - dt.timedelta(hours=17.5), 5.4),
    fontsize=7.7, color='#222222', va='center',
    arrowprops=dict(arrowstyle='->', color='#333333', lw=1.0),
)
ax1.set_title('(a) Cross-Dimension Pollination (dim-256 & dim-1024)', fontsize=9.4, pad=8, fontweight='bold')
ax1.set_ylabel('Cumulative Accepted ΔHV (%)')
ax1.xaxis.set_major_formatter(mdates.DateFormatter('%b %d\n%H:%M'))
ax1.xaxis.set_major_locator(mdates.HourLocator(interval=18))
ax1.set_ylim(-0.3, 11.4)
ax1.legend(loc='upper left', frameon=True, framealpha=0.92, fontsize=8.2)

cands = [
    ('slidedual104', 14.7, True),
    ('sd128leg6', 14.9, True),
    ('sd128-b64-t5\n(1st post-guard)', 15.17, True),
    ('compact75-t12', 18.0, False),
    ('sd128leg6-nodew', 25.1, False),
    ('t3-sharp247', 25.1, False),
    ('leg21-cutv2full', 38.2, False),
    ('sd128_s104v2', 53.1, False),
]
labels = [c[0] for c in cands]
sizes = [c[1] for c in cands]
colors = ['#2a7b4f' if c[2] else '#b83a3a' for c in cands]
y_pos = list(range(len(cands)))
bars = ax2.barh(y_pos, sizes, color=colors, height=0.62, edgecolor='none', alpha=0.92)
ax2.axvline(17.5, color='#222222', linestyle='--', linewidth=1.2)
ax2.annotate(
    'Guard cap (17.5 MB)',
    xy=(17.5, 2.55),
    xytext=(34.5, 2.55),
    fontsize=7.7, color='#222222', va='center',
    arrowprops=dict(arrowstyle='->', color='#333333', lw=1.0),
)
ax2.set_yticks(y_pos)
ax2.set_yticklabels(labels, fontsize=7.8)
ax2.invert_yaxis()
ax2.set_xlabel('Total .lean Source Size (MB)')
ax2.set_title('(b) dim-128 Source Size vs. Yukon 1,800s CI Timeout', fontsize=9.4, pad=8, fontweight='bold')
for b, (_, sz, ok) in zip(bars, cands):
    tag = 'PASS' if ok else 'TIMEOUT'
    ax2.text(
        sz + 0.9, b.get_y() + b.get_height() / 2,
        f'{sz:.1f} MB ({tag})', va='center', fontsize=7.3,
        color='#1d5a38' if ok else '#8f2424', fontweight='bold',
    )
ax2.set_xlim(0, 71)

plt.tight_layout(w_pad=2.4)
fig.savefig(FIG_DIR / 'fig1_interventions.pdf', bbox_inches='tight')
fig.savefig(FIG_DIR / 'fig1_interventions.png', bbox_inches='tight', dpi=220)
plt.close(fig)

# ==========================================
# FIGURE 2: Daily Acceptance & Per-Track Yield
# ==========================================
fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.6, 3.65), dpi=220)

days = ['2026-12-23', '2026-12-24', '2026-12-25', '2026-12-26', '2026-12-27', '2026-12-28']
day_lbls = ['Dec 23', 'Dec 24', 'Dec 25', 'Dec 26', 'Dec 27', 'Dec 28*']
acc_cnt = []
rej_cnt = []
for d in days:
    arr = [s for s in subs if s['day'] == d and s['dim'] in (64, 128, 256, 512, 1024)]
    a = sum(1 for x in arr if x['accepted'])
    acc_cnt.append(a)
    rej_cnt.append(len(arr) - a)

x = list(range(len(days)))
ax1.bar(x, acc_cnt, color='#2a7b4f', width=0.58, label='Accepted (LIVE)')
ax1.bar(x, rej_cnt, bottom=acc_cnt, color='#b83a3a', width=0.58, label='Rejected / CI Timeout')
for i, (a, r) in enumerate(zip(acc_cnt, rej_cnt)):
    tot = a + r
    pct = 100.0 * a / tot if tot else 0
    ax1.text(i, tot + 0.6, f'{a}/{tot}\n({pct:.0f}%)', ha='center', va='bottom', fontsize=7.6)
ax1.set_xticks(x)
ax1.set_xticklabels(day_lbls, fontsize=8.3)
ax1.set_ylabel('Submissions (Focus Tracks)')
ax1.set_ylim(0, 31.0)
ax1.set_title('(a) Daily Yukon CI Acceptance (Dec 23–28 UTC)', fontsize=9.4, pad=8, fontweight='bold')
ax1.legend(loc='upper right', frameon=True, framealpha=0.92, fontsize=7.8)

dims = [64, 128, 256, 512, 1024]
dim_lbls = [f'dim-{d}' for d in dims]
dhvs = [dim_stats[d]['dhv_pct_post_b'] for d in dims]
costs = [dim_stats[d]['ds_cost'] for d in dims]
accs = [dim_stats[d]['acc_post_b'] for d in dims]

bars = ax2.bar(range(len(dims)), dhvs, color='#1f5a8c', width=0.56, alpha=0.92)
for i, (b, dhv, cost, ac) in enumerate(zip(bars, dhvs, costs, accs)):
    ax2.text(i, dhv + 0.35, f'+{dhv:.2f}%\n({ac} hits, ${cost:.0f})', ha='center', va='bottom', fontsize=7.5)
ax2.set_xticks(range(len(dims)))
ax2.set_xticklabels(dim_lbls, fontsize=8.5)
ax2.set_ylabel('Cumulative Accepted ΔHV (%)')
ax2.set_ylim(0, 17.8)
ax2.set_title('(b) Post-Rebaseline Yield & Equiv. Cost (USD 0.14/0.28 per Mtok)', fontsize=9.1, pad=8, fontweight='bold')

plt.tight_layout(w_pad=2.4)
fig.savefig(FIG_DIR / 'fig2_daily_and_efficiency.pdf', bbox_inches='tight')
fig.savefig(FIG_DIR / 'fig2_daily_and_efficiency.png', bbox_inches='tight', dpi=220)
plt.close(fig)
print("Generated figures successfully.")
