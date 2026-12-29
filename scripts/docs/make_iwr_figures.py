"""Regenerate the figures for docs/how-it-works/iwr6843.md.

Data: scripts/docs/data/ (swing.json from one labelled recording, kiosk_shift*.json from kiosk_off.py);
the settings and ball-line numbers are from the 2026-11-30 workbench reports.
Usage: uv run --extra analysis python scripts/docs/make_iwr_figures.py [out dir] [--png]
"""
import json, math
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
# Usage: python scripts/docs/make_iwr_figures.py [out dir] [--png]
# SVGs go to docs/assets/ by default; --png also writes PNG previews.
PNG = '--png' in sys.argv
_ARGS = [a for a in sys.argv[1:] if a != '--png']
OUT = os.path.join(_ARGS[0] if _ARGS else os.path.join(HERE, '..', '..', 'docs', 'assets'), '')
DATA = os.path.join(HERE, 'data') + '/'
C = dict(pre='#7F77DD', imp='#D85A30', ball='#1D9E75', ops='#378ADD', gray='#888780', club='#BA7517', text='#2C2C2A')
# Text stays text (not glyph paths), and no timestamp or random ids, so the
# SVGs stay small and regenerate byte-identically.
plt.rcParams.update({'svg.fonttype': 'none', 'svg.hashsalt': 'openflight'})
plt.rcParams.update({'font.size': 10, 'font.family': 'sans-serif', 'font.sans-serif': ['DejaVu Sans', 'Arial', 'Helvetica'], 'axes.spines.top': False, 'axes.spines.right': False,
                     'figure.facecolor': 'white', 'savefig.facecolor': 'white'})
def save(fig, name):
    fig.savefig(OUT + name + '.svg', bbox_inches='tight', metadata={'Date': None})
    if PNG:
        fig.savefig(OUT + name + '.png', dpi=160, bbox_inches='tight')
    plt.close(fig)
def box(ax, x, y, w, h, title, sub, color):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle='round,pad=0.02,rounding_size=0.08', fc=color + '22', ec=color, lw=1))
    ax.text(x + w/2, y + h*0.62, title, ha='center', va='center', fontsize=10, weight='bold', color=C['text'])
    ax.text(x + w/2, y + h*0.3, sub, ha='center', va='center', fontsize=8.5, color='#444441')
def arrow(ax, x1, y1, x2, y2, color='#5F5E5A'):
    ax.annotate('', xy=(x2, y2), xytext=(x1, y1), arrowprops=dict(arrowstyle='->', color=color, lw=1))

# 1 signal chain
fig, ax = plt.subplots(figsize=(10, 3.4)); ax.axis('off'); ax.set_xlim(0, 10); ax.set_ylim(0, 3.4)
row1 = [('Chirps', '3 TX x 12 loops\n36 chirps / frame'), ('Range FFT', '128 bins, 4.69 cm\n53-bin window'),
        ('12 virtual ch.', '3 TX x 4 RX\nper range bin'), ('L3 ring', 'every frame kept\nuntil the freeze')]
row2 = [('Trigger', 'club track\n+ ball-leave'), ('Trackers', 'club, ball\nrange + angles'), ('Angles', 'az: TX1 pair\nel: 8 elements'), ('Result', 'speed, launch,\npath -> Pi')]
for i, (t, s) in enumerate(row1):
    box(ax, 0.2 + i*2.5, 2.0, 2.0, 1.1, t, s, C['pre'])
    if i: arrow(ax, 0.2 + i*2.5 - 0.48, 2.55, 0.2 + i*2.5 - 0.02, 2.55)
for i, (t, s) in enumerate(row2):
    box(ax, 0.2 + i*2.5, 0.3, 2.0, 1.1, t, s, C['ball'] if i != 0 else C['imp'])
    if i: arrow(ax, 0.2 + i*2.5 - 0.48, 0.85, 0.2 + i*2.5 - 0.02, 0.85)
arrow(ax, 1.2, 1.98, 1.2, 1.42)
ax.text(1.32, 1.7, 'every frame', fontsize=8, color='#5F5E5A')
save(fig, 'iwr-signal-chain')

# 2 frame timing 2 ms vs 3 ms
fig, ax = plt.subplots(figsize=(10, 2.6))
for row, (period, label) in enumerate([(2.0, '2 ms frame (default)'), (3.0, '3 ms frame')]):
    y = 1 - row
    for k in range(3):
        t0 = k * period
        ax.add_patch(Rectangle((t0, y - 0.3), 1.62, 0.6, fc=C['pre'] + '55', ec=C['pre']))
        ax.add_patch(Rectangle((t0 + 1.62, y - 0.3), period - 1.62, 0.6, fc='#F1EFE8', ec=C['gray']))
    ax.text(-0.1, y, label, ha='right', va='center')
ax.text(0.81, 1, '36 chirps\n1.62 ms', ha='center', va='center', fontsize=8)
ax.annotate('idle 0.38 ms', xy=(1.81, 1.3), xytext=(2.6, 1.6), fontsize=8.5, color=C['imp'], arrowprops=dict(arrowstyle='->', color=C['imp'], lw=0.8))
ax.annotate('idle 1.38 ms', xy=(2.31, 0.3), xytext=(3.4, 0.62), fontsize=8.5, arrowprops=dict(arrowstyle='->', color='#5F5E5A', lw=0.8))
ax.set_xlim(-3.2, 9.2); ax.set_ylim(-0.5, 1.9); ax.set_yticks([]); ax.set_xlabel('time (ms)'); ax.spines['left'].set_visible(False)
save(fig, 'iwr-frame-timing')

# 3 capture modes timeline
modes = [('Wide 3 ms (validated)', 3, 9, 7, 8), ('Wide 2 ms Hann (default)', 2, 9, 7, 8),
         ('Adaptive16 3 ms (47f)', 3, 24, 7, 16), ('Adaptive16 2 ms (64f)', 2, 24, 7, 33)]
fig, ax = plt.subplots(figsize=(10, 4.4))
for i, (name, p, pre, imp, ball) in enumerate(modes):
    y = 6 - i
    ax.barh(y, pre*p, left=-pre*p, color=C['pre'], height=0.55)
    ax.barh(y, imp*p, left=0, color=C['imp'], height=0.55)
    ax.barh(y, ball*p, left=imp*p, color=C['ball'], height=0.55)
    ax.text(-pre*p - 3, y, name, ha='right', va='center')
    ax.text((imp+ball)*p + 3, y, f'{(pre+imp+ball)*p} ms, {ball} ball frames', va='center', fontsize=8.5)
for y, (name, a, b, col) in zip([2, 1], [('OPS S#16 around S! (self-trigger, sound)', -68, 68, C['ops']), ('OPS S#6 own trigger (hardware mode)', -25.6, 111, C['ops'])]):
    ax.barh(y, -a, left=a, color=col + '88', height=0.55); ax.barh(y, b, left=0, color=col, height=0.55)
    ax.text(a - 3, y, name, ha='right', va='center')
ax.axvline(0, color='#2C2C2A', lw=1, ls='--'); ax.text(1, 6.65, 'fire / trigger', fontsize=8.5)
ax.set_yticks([]); ax.spines['left'].set_visible(False); ax.set_xlim(-200, 190); ax.set_ylim(0.4, 7)
ax.set_xlabel('time from the trigger (ms)')
from matplotlib.patches import Patch
ax.legend(handles=[Patch(color=C['pre'], label='IWR pre'), Patch(color=C['imp'], label='IWR impact'), Patch(color=C['ball'], label='IWR ball'),
                   Patch(color=C['ops'] + '88', label='OPS before'), Patch(color=C['ops'], label='OPS after')], loc='lower center', bbox_to_anchor=(0.5, -0.32), fontsize=8, frameon=False, ncol=5)
save(fig, 'capture-modes-timeline')

# 4 trigger chains: what starts each path, what it freezes, what that saves and its limits
fig, ax = plt.subplots(figsize=(11, 6.6)); ax.axis('off'); ax.set_xlim(0, 11); ax.set_ylim(0, 6.6)
def step(ax, x, y, title, sub, color, built):
    ax.add_patch(FancyBboxPatch((x, y), 2.05, 0.95, boxstyle='round,pad=0.02,rounding_size=0.08', fc=color + ('22' if built else '0A'), ec=color, lw=1, ls='-' if built else '--'))
    ax.text(x + 1.025, y + 0.72, title, ha='center', va='center', fontsize=9.5, weight='bold', color=C['text'])
    ax.text(x + 1.025, y + 0.32, sub, ha='center', va='center', fontsize=8, color='#444441', linespacing=1.15)
lanes = [
    ('Sound', True, C['gray'],
     [('Impact sound', 'reaches the mic ~6 ms\nafter impact (2 m of air)'), ('GATE pin', 'to the OPS trigger input\nand a Pi pin'), ('Both freeze', 'OPS on the pin, S#16;\nIWR on the Pi\'s command')],
     'Saves: OPS and IWR on\nevery shot, whatever\nthe IWR\'s rules say',
     'Limits: needs the detector board; a loud bay fires it; 2.9 ms later for every metre of air'),
    ("OPS's own speed", True, C['ops'],
     [('Outbound > 25 mph', "the OPS's own threshold,\nin 4.3 ms blocks"), ('OPS freezes itself', 'S#6: 26 ms before,\n111 ms after'), ('Pi gets the data', '111 ms and the\ntransfer later')],
     'Saves: the OPS only.\nNothing freezes the IWR',
     'Limits: reads speed only, so anything over 25 mph in its beam fires it: a practice swing, a club with no ball.\nWhen it fires against impact is not measured; OPS firmware 1.3.2 or later'),
    ('IWR self-trigger', True, C['imp'],
     [('Club crosses the bin', 'or the ball leaves and\nis seen again'), ('Board tells the Pi', 'UART notice; delay\nnot measured (#388)'), ('Pi sends S!', 'OPS freezes 0.17 ms\nlater, S#16')],
     'Saves: IWR and OPS,\nbut only the moments\nthe rules fire on',
     'Limits: reads at most 29 bins (1.36 m) round the tee; fired -12 to +15 ms from launch on 57 of 71 swings (fw 1.0.4)'),
    ('Not built:\nOPS speed\nfreezes the IWR', False, C['pre'],
     [('OPS speed trigger', 'does its pin move on its\nown trigger? not known'), ('Pi sees the pin', 'one wire to a Pi pin,\nas the sound edge'), ('Pi freezes the IWR', 'the command the\nsound path sends')],
     'Would save: OPS with\nS#6, and the IWR without\nits own rules (#494)',
     'Limits: freezes the IWR on anything that fires the OPS. The 48 ms ring holds the shot only if the pin\nmoves within 18 ms after impact, and not long before it'),
]
for r, (lane, built, col, steps, saves, limits) in enumerate(lanes):
    y = 5.35 - r*1.62
    ax.text(0.05, y + 0.48, lane, fontsize=9.5, weight='bold', va='center', linespacing=1.2)
    for i, (t, s) in enumerate(steps):
        x = 1.75 + i*2.3
        step(ax, x, y, t, s, col, built)
        if i: arrow(ax, x - 0.23, y + 0.48, x - 0.02, y + 0.48)
    ax.text(8.6, y + 0.48, saves, fontsize=8.5, va='center', color=C['text'], linespacing=1.25)
    ax.text(1.75, y - 0.13, limits, fontsize=8, va='top', color='#5F5E5A', linespacing=1.3)
save(fig, 'trigger-chains')

# 4b what each buffer keeps around impact, and what not knowing the fire time costs.
# Bars are drawn for a freeze at impact; the band is where the self-trigger fired.
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
FIRE_LO, FIRE_HI = -12.0, 15.0   # fire minus labelled launch, ms: 71 labelled swings at kiosk settings, firmware 1.0.4 (iwr6843/monitor.py)
SEG = 128/30.0                   # one OPS S#n segment, ms
NEED = 34.0                      # what the OPS processing needs before the ball, ms
fig, ax = plt.subplots(figsize=(10.5, 6.0))
def kept(ax, y, pre, post, spare=0.0, faint=False):
    a = 0.45 if faint else 1.0
    ax.barh(y, pre, left=-pre, height=0.5, color=C['club'], alpha=0.40*a)
    ax.barh(y, post, left=0, height=0.5, color=C['ball'], alpha=0.85*a)
    if spare: ax.barh(y, spare, left=-pre, height=0.5, fc='none', ec='#5F5E5A', hatch='////', lw=0)
ax.axvspan(FIRE_LO, FIRE_HI, color=C['imp'], alpha=0.10, lw=0)
ax.axvline(0, color='#2C2C2A', ls='--', lw=1); ax.text(0, 8.12, 'impact', fontsize=8.5, ha='center')
ax.text(-168, 7.55, 'OPS243 buffer, 137 ms', fontsize=9.5, weight='bold', va='center')
ops_rows = [(6.8, 'Sound or IWR self-trigger: S#16', 16, False, 'ball: 68 ms (56 to 83 as the fire moves)'),
            (5.6, 'If the fire time were known: S#8', 8, False, 'ball: 102 ms, half as much again'),
            (4.4, "OPS's own speed trigger: S#6", 6, True, 'ball: up to 111 ms')]
for y, name, seg, faint, note in ops_rows:
    kept(ax, y, seg*SEG, (32 - seg)*SEG, spare=seg*SEG - NEED if seg == 16 else 0.0, faint=faint)
    ax.text(-168, y, name, va='center', fontsize=9)
    ax.text((32 - seg)*SEG + 2, y, note, va='center', fontsize=8.5)
    if not faint: ax.plot([-NEED, 0], [y - 0.34, y - 0.34], color=C['ops'], lw=3, solid_capstyle='butt')
ax.text(-16*SEG, 7.14, 'spare 34 ms: kept in case the fire is late', fontsize=8, color='#5F5E5A', va='bottom')
ax.text(-6*SEG, 4.0, 'drawn as if it fired at impact: when it fires is not measured', fontsize=8, color='#5F5E5A', va='top')
ax.text(-168, 2.95, 'IWR6843 ring', fontsize=9.5, weight='bold', va='center')
iwr_rows = [(2.2, 'Wide 2 ms (default), 48 ms', 18, 30), (1.0, 'Adaptive16 2 ms, 128 ms', 48, 80)]
for y, name, pre, post in iwr_rows:
    kept(ax, y, pre, post)
    ax.text(-168, y, name, va='center', fontsize=9)
    ax.text(post + 2, y, f'ball: {post} ms ({post + FIRE_LO:.0f} to {post + FIRE_HI:.0f})', va='center', fontsize=8.5)
ax.text(-18, 1.82, 'a fire more than 18 ms late loses the impact', fontsize=8, color='#5F5E5A', va='top', ha='right')
ax.set_xlim(-170, 190); ax.set_ylim(0.4, 8.4); ax.set_yticks([]); ax.spines['left'].set_visible(False)
ax.set_xticks([-75, -50, -25, 0, 25, 50, 75, 100]); ax.spines['bottom'].set_bounds(-80, 115)
ax.set_xlabel('time relative to impact (ms)', x=0.47)
ax.legend(handles=[Patch(color=C['club'], alpha=0.40, label='kept before impact'), Patch(color=C['ball'], alpha=0.85, label='kept after impact: ball and spin'),
                   Patch(fc='none', ec='#5F5E5A', hatch='////', lw=0, label='spare, held for a late fire'),
                   Line2D([0], [0], color=C['ops'], lw=3, label='34 ms the OPS needs before the ball'),
                   Patch(color=C['imp'], alpha=0.10, label='where the self-trigger fired (-12 to +15 ms, fw 1.0.4 replay)')],
          fontsize=8, frameon=False, loc='upper center', bbox_to_anchor=(0.47, -0.11), ncol=3)
save(fig, 'trigger-windows')

# 4c how far the ball is from the tee when each buffer stops recording (theory: speed x time, echo by 1/R^4)
TEE_M = 2.0
reach = [('IWR wide 2 ms, 30 ms', 30, 's', C['pre'], True), ('OPS S#16, 68 ms', 68, 'o', C['ops'], True), ('OPS S#6, 111 ms', 111, 'o', C['ops'], False)]
reach_clubs = [('Driver', 61), ('7-iron', 43), ('Wedge', 31), ('Chip', 15)]   # typical radial ball speed, m/s
fig, ax = plt.subplots(figsize=(10, 4.3))
for i, (club, v) in enumerate(reach_clubs):
    y = len(reach_clubs) - 1 - i
    ax.plot([0, v*0.111], [y, y], color='#B4B2A9', lw=1.2, zorder=1)
    ax.text(-0.12, y, f'{club} ({v} m/s)', ha='right', va='center', fontsize=9)
    for name, ms, marker, col, filled in reach:
        ax.plot(v*ms/1000, y, marker, ms=8, mfc=col if filled else 'white', mec=col, mew=1.5, zorder=3)
win_m = 48*6.0/128
ax.axvline(win_m, color=C['pre'], lw=1, ls=':'); ax.text(win_m + 0.05, 3.62, 'IWR capture window ends', fontsize=8, color='#5F5E5A')
ax.axvline(6.0 - TEE_M, color=C['pre'], lw=1, ls='--'); ax.text(6.0 - TEE_M + 0.05, 3.62, "IWR's last range bin", fontsize=8, color='#5F5E5A')
ax.set_xlim(0, 7.2); ax.set_ylim(-0.6, 3.9); ax.set_yticks([]); ax.spines['left'].set_visible(False)
ax.set_xlabel('ball distance past a 2.0 m tee when the buffer stops (m)')
top = ax.secondary_xaxis('top', functions=(lambda d: d, lambda d: d))
top.set_xticks([0, 1, 2, 3, 4, 5, 6, 7]); top.set_xticklabels([f'{40*np.log10(TEE_M/(TEE_M + d)):.0f}' for d in range(8)])
top.set_xlabel("ball's echo there against the ball on the tee (dB)", fontsize=9)
ax.legend(handles=[Line2D([0], [0], marker=m, ls='', ms=8, mfc=c if f else 'white', mec=c, mew=1.5, label=n) for n, _, m, c, f in reach],
          fontsize=8, frameon=False, loc='lower right')
save(fig, 'trigger-reach')

# 5 real swing
s = json.load(open(DATA + 'swing.json'))
mti = np.array([[np.nan if v is None else v for v in row] for row in s['mti']], dtype=float)
p = s['period_us'] / 1000
bw = 6.0 / 128
fig, ax = plt.subplots(figsize=(9, 5))
n = mti.shape[0]
ext = [-0.5*p, (n-0.5)*p, s['bin0']*bw, s['width']*bw]
vmax = np.nanpercentile(mti, 99.5)
im = ax.imshow(mti.T, origin='lower', aspect='auto', extent=ext, cmap='Greys', vmin=vmax-35, vmax=vmax)
cf, cb = zip(*s['club']); bf, bb = zip(*s['ball'])
ax.plot(np.array(cf)*p, np.array(cb)*bw, 'o', color=C['club'], ms=5, label='club (labelled)')
ax.plot(np.array(bf)*p, np.array(bb)*bw, 'o', color=C['ball'], ms=5, label='ball (labelled)')
ax.axhline(s['ball_bin']*bw, color=C['ball'], ls=':', lw=1); ax.text(48, s['ball_bin']*bw+0.03, 'ball on the tee', color=C['ball'], fontsize=8.5)
ax.axhline(s['tee_bin']*bw, color=C['imp'], ls='--', lw=1); ax.text(48, s['tee_bin']*bw-0.09, 'trigger bin (2 bins short)', color=C['imp'], fontsize=8.5)
ax.axvline(s['fired']*p, color=C['imp'], lw=1.5); ax.text(s['fired']*p+0.6, ext[3]-0.15, 'self-trigger fires', color=C['imp'], fontsize=8.5)
ax.set_xlabel('time (ms)'); ax.set_ylabel('range from the antenna (m)')
ax.legend(loc='lower right', fontsize=8.5, frameon=True)
fig.colorbar(im, ax=ax, label='moving energy (dB)', fraction=0.04)
save(fig, 'real-swing-range-time')

# 6 fire timing on the sound-triggered recordings (kiosk_off.py output)
fig, axes = plt.subplots(1, 2, figsize=(10, 3.6), sharey=True)
for ax, (f, title) in zip(axes, [('kiosk_shift0.json', "trigger bin 2 bins short of the ball\n(the replay test's setting)"), ('kiosk_shift4.json', 'kiosk default: + 0.2 m offset\n(2 bins past the ball)')]):
    d = json.load(open(DATA + f))
    club = [x['offset'] for x in d if x['offset'] is not None and not x['leave']]
    leave = [x['offset'] for x in d if x['offset'] is not None and x['leave']]
    never = sum(x['offset'] is None for x in d)
    ax.hist([club, leave], bins=np.arange(-22.5, 17.5, 1.5), stacked=True, color=[C['imp'], C['ball']], label=[f'club track ({len(club)})', f'ball-leave ({len(leave)})'])
    ax.bar(21, never, width=2.5, color=C['gray'], label=f'never ({never})')
    ax.set_xticks([-20, -10, 0, 10, 21]); ax.set_xticklabels(['-20', '-10', '0', '10', 'none'])
    ax.axvline(0, color='#2C2C2A', lw=0.8, ls='--'); ax.set_title(title, fontsize=9.5)
    ax.legend(fontsize=8, frameon=False, loc='upper left'); ax.set_xlabel('fire minus labelled launch (ms)')
axes[0].set_ylabel('swings (34 labelled)')
save(fig, 'self-trigger-fire-timing-repo')

# 7 samples theory
names = ['Wide 3 ms', 'Wide 2 ms', 'Adaptive 3 ms', 'Adaptive 2 ms']
NB = [(8, 3), (8, 2), (16, 3), (33, 2)]
rel = [1/(dt*math.sqrt(N*(N*N-1))) for N, dt in NB]; rel = [r/rel[0] for r in rel]
fig, ax = plt.subplots(figsize=(8, 3.4))
bars = ax.bar(names, rel, color=[C['gray'], C['pre'], C['ball'], C['ball']])
for b, r, (N, dt) in zip(bars, rel, NB):
    ax.text(b.get_x()+b.get_width()/2, r+0.03, f'{r:.2f}x\n{N} frames, {N*dt} ms', ha='center', fontsize=8.5)
ax.set_ylabel('launch-angle noise\n(relative to wide 3 ms)'); ax.set_ylim(0, 1.8)
ax.text(3.45, 1.62, 'theory: line fit, equal noise per frame\nonly wide 3 ms has reference data (0.86 deg MAE)', ha='right', fontsize=8.5, color='#5F5E5A')
save(fig, 'samples-vs-noise')

# 8 shots needed
n = np.arange(10, 201)
se = 0.6/np.sqrt(n)
fig, ax = plt.subplots(figsize=(8, 3.2))
ax.plot(n, 2*math.sqrt(2)*se, color=C['imp'])
for k in (30, 50, 100):
    v = 2*math.sqrt(2)*0.6/math.sqrt(k); ax.plot(k, v, 'o', color=C['imp']); ax.text(k+3, v+0.01, f'{k} shots: {v:.2f} deg', fontsize=8.5)
ax.set_xlabel('shots per profile (same club, same setup)'); ax.set_ylabel('smallest MAE difference\nyou can trust (deg)')
save(fig, 'shots-needed')

# 9 improvement loop
fig, ax = plt.subplots(figsize=(10, 2.2)); ax.axis('off'); ax.set_xlim(0, 10); ax.set_ylim(0, 2.2)
steps = [('Record', '--debug, taped tee'), ('Label', 'dump viewer'), ('Replay', 'tests + fit_constants'), ('Change', 'firmware / tunables'), ('Soak + field', 'stats, reference')]
for i, (t, sub) in enumerate(steps):
    box(ax, 0.1 + i*2.0, 0.8, 1.7, 1.0, t, sub, C['ball'] if i < 3 else C['pre'])
    if i: arrow(ax, 0.1 + i*2.0 - 0.28, 1.3, 0.1 + i*2.0 - 0.02, 1.3)
ax.plot([8.95, 8.95, 0.95], [0.78, 0.45, 0.45], color='#5F5E5A', lw=1); arrow(ax, 0.95, 0.45, 0.95, 0.78)
ax.text(4.95, 0.2, 'new captures go back into the corpus', ha='center', fontsize=8.5, color='#5F5E5A')
save(fig, 'improvement-loop')

# A settings replay on live self-trigger dumps (trigger-replay-2026-11-30)
sets = ['Live\n+0.2 m', 'On the tee\n(-2 bins)', '+0.4 m\n(+2 bins)', '+0.6 m\n(+4 bins)']
real = [67, 60, 48, 38]; ontime = [65, 16, 42, 26]; false = [13, 8, 6, 5]
x = np.arange(4); w = 0.26
fig, ax = plt.subplots(figsize=(9, 3.8))
b1 = ax.bar(x - w, [r/67*100 for r in real], w, color=C['ball'], label='real shots that fire (of 67)')
b2 = ax.bar(x, [o/67*100 for o in ontime], w, color=C['pre'], label='fire on time, within 2 ms (of 67)')
b3 = ax.bar(x + w, [f/13*100 for f in false], w, color=C['imp'], label='false triggers that fire (of 13)')
for bars, vals in ((b1, real), (b2, ontime), (b3, false)):
    for b, v in zip(bars, vals): ax.text(b.get_x()+b.get_width()/2, b.get_height()+1.5, str(v), ha='center', fontsize=8.5)
ax.set_xticks(x); ax.set_xticklabels(sets); ax.set_ylabel('% of each group'); ax.set_ylim(0, 115)
ax.legend(fontsize=8.5, frameon=False, ncol=3, loc='upper center', bbox_to_anchor=(0.5, 1.12))
save(fig, 'self-trigger-settings-replay')

# B live fire after impact
fig, ax = plt.subplots(figsize=(9, 2.6))
for y, (name, med, lo, hi, col) in enumerate([('Robin, 17 shots', 3, 0, 12, C['ball']), ('Hugo 2026-11-01, 41 shots', 24, 18, 34, C['imp'])]):
    ax.plot([lo, hi], [y, y], color=col, lw=6, solid_capstyle='butt', alpha=0.6); ax.plot(med, y, 'o', color=col, ms=9)
    ax.text(hi + 1.5, y, f'median +{med} ms (10-90%: +{lo} to +{hi})', va='center', fontsize=8.5)
ax.axvspan(-18, 0, color=C['pre'], alpha=0.15); ax.text(-17, 1.45, '~18 ms kept before the fire', fontsize=8.5, color=C['pre'])
ax.axvline(0, color='#2C2C2A', ls='--', lw=1); ax.text(0.5, -0.6, 'impact', fontsize=8.5)
ax.set_yticks([0, 1]); ax.set_yticklabels(['Robin', 'Hugo']); ax.set_xlim(-20, 70); ax.set_ylim(-0.8, 1.8)
ax.set_xlabel('live fire minus impact from the ball line (ms)')
save(fig, 'live-fire-after-impact')

# C impact fit schematic
fig, ax = plt.subplots(figsize=(8, 4))
t = np.linspace(-20, 20, 200); R = 2.0
ax.axhline(R, color=C['ball'], ls=':', lw=1); ax.text(-19.5, R + 0.02, "ball's range", color=C['ball'], fontsize=8.5)
ax.axhspan(R - 0.14, R + 0.14, color='#F1EFE8'); ax.text(-19.5, R - 0.12, 'tee band: echoes merge', fontsize=8.5, color='#5F5E5A')
ci = lambda tt: R + 0.040 * tt; co = lambda tt: R + 0.028 * tt; bo = lambda tt: R + 0.065 * tt
pts = dict(club_in=(np.array([-16, -13, -10, -7]), ci, C['club']), club_out=(np.array([7, 10, 13]), co, C['pre']), ball_out=(np.array([5, 8, 11, 14]), bo, C['ball']))
for name, (tt, f, col) in pts.items():
    ax.plot(tt, f(tt), 'o', color=col, ms=6, label=name.replace('_', ' '))
    tl = np.linspace(tt.min(), 0, 20) if tt.min() < 0 else np.linspace(0, tt.max(), 20)
    ax.plot(tl, f(tl), color=col, lw=1, ls='--')
ax.plot(0, R, '*', color=C['imp'], ms=16, label='fused impact (inverse variance)')
ax.axvline(-3, color='#2C2C2A', lw=1); ax.text(-2.6, 2.75, 'trigger fired\n(provisional)', fontsize=8.5)
ax.annotate('', xy=(0, 2.62), xytext=(-3, 2.62), arrowprops=dict(arrowstyle='<->', color=C['imp'])); ax.text(-2.8, 2.52, 'refined - trigger', fontsize=8, color=C['imp'])
ax.set_xlabel('time (ms, illustrative)'); ax.set_ylabel('range (m)'); ax.set_ylim(1.3, 2.95)
ax.legend(fontsize=8.5, frameon=False, loc='lower right')
save(fig, 'impact-fit')

# D ball tracker vs line search
fig, ax = plt.subplots(figsize=(8, 3.2))
groups = ['86 self-trigger shots\n(right speed)', '71 sound-triggered dumps\n(right track)']
board = [9/86*100, 25/71*100]; line = [50/86*100, 65/71*100]
x = np.arange(2); w = 0.32
bb = ax.bar(x - w/2, board, w, color=C['gray'], label='board ball tracker (live)')
bl = ax.bar(x + w/2, line, w, color=C['ball'], label='line search (l3_ball_line, on the board since fw 1.0.6)')
for b, v in zip(list(bb) + list(bl), ['9', '25', '50', '65']): ax.text(b.get_x()+b.get_width()/2, b.get_height()+1.5, v, ha='center', fontsize=8.5)
ax.set_xticks(x); ax.set_xticklabels(groups); ax.set_ylabel('% found'); ax.set_ylim(0, 110); ax.legend(fontsize=8.5, frameon=False, loc='upper left')
save(fig, 'ball-tracker-vs-line')

BW = 6.0/128
SEP_M = 10*BW          # ball separates from the club ~10 bins past the tee (ball-line report)
WIN_M = 48*BW          # post window ends ~48 bins past the tee (tee_relative_config)
clubs = [('Driver', 61), ('7-iron', 43), ('Wedge', 31), ('Chip', 15)]   # typical radial ball speed, m/s, illustrative

# E timing budget: delay from impact to the OPS freeze
fig, ax = plt.subplots(figsize=(10, 3.9))
rows = [('OPS S#16 (68 ms before S!)', 68 - 34, C['ops']), ('OPS S#10 (42.7 ms before S!)', 42.7 - 34, C['ops']),
        ('IWR wide 2 ms (18 ms ring before fire)', 18, C['pre']), ('IWR adaptive 2 ms (48 ms before fire)', 48, C['pre'])]
for i, (name, ok, col) in enumerate(rows):
    y = 4 - i
    ax.barh(y, ok, color=col, height=0.5); ax.barh(y, 80 - ok, left=ok, color='#F1EFE8', height=0.5)
    ax.text(-1.5, y, name, ha='right', va='center', fontsize=9)
    ax.text(ok + 1, y, f'up to {ok:.0f} ms late', va='center', fontsize=8.5)
ax.axvspan(18, 34, ymin=0, ymax=0.06, color=C['imp']); ax.text(35, 0.42, "Hugo's late fires +18..+34 ms", fontsize=8.5, color=C['imp'])
ax.axvline(0, color='#2C2C2A', ls='--', lw=1); ax.text(0.5, 0.55, 'impact', fontsize=8.5)
ax.set_xlim(0, 80); ax.set_ylim(0.3, 4.9); ax.set_yticks([]); ax.spines['left'].set_visible(False)
ax.set_xlabel('how late the freeze can come after impact and still keep what the processing needs (ms)')
save(fig, 'trigger-timing-budget')

# G distance trade-offs
d = np.linspace(1.3, 3.0, 200)
fig, axes = plt.subplots(1, 2, figsize=(10, 3.8))
ax = axes[0]
ax.plot(d, 40*np.log10(2.0/d), color=C['imp'], label='club / ball at the tee (IWR and OPS)')
ax.plot(d, 40*np.log10((2.0 + WIN_M)/(d + WIN_M)), color=C['ball'], label='ball at the end of the IWR window')
ax.axvspan(1.3, 2.0, color=C['ops'], alpha=0.08); ax.text(1.33, -7.2, 'OPS saturates from the club\n(OPS team; charts to confirm)', fontsize=8, color=C['ops'])
ax.axhline(0, color='#888780', lw=0.6)
ax.set_xlabel('tee distance from the radar (m)'); ax.set_ylabel('signal vs a 2.0 m tee (dB)'); ax.legend(fontsize=8, frameon=False, loc='upper right')
ax = axes[1]
noise = ((d + 1.1)/(2.0 + 1.1))**3
ax.plot(d, noise, color=C['pre'], label='IWR launch-angle noise (noise-limited, ~R^3)')
ax2 = ax.twinx(); ax2.spines['right'].set_visible(True)
sepb = (np.sqrt(d**2 + 0.6**2) - d)/BW
ax2.plot(d, sepb, color=C['club'], ls='--', label="golfer's hands vs ball, range gap (bins)")
ax2.set_ylabel('range gap (bins)', color=C['club'])
ax.set_xlabel('tee distance from the radar (m)'); ax.set_ylabel('relative to a 2.0 m tee')
h1, l1 = ax.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels(); ax.legend(h1+h2, l1+l2, fontsize=8, frameon=False, loc='upper center')
for a in (axes[0], axes[1]):
    for x0 in (1.8, 2.0): a.axvline(x0, color='#2C2C2A', lw=0.6, ls=':')
fig.tight_layout()
save(fig, 'distance-tradeoffs')

# H calibration effects, five small panels
fig, axs = plt.subplots(1, 5, figsize=(15, 3.4))
ax = axs[0]
phi = 0.274*(np.arange(8) - 3.5); err = np.array([0.278, 0.379, 0.426, 0.312, -0.427, -0.322, -0.243, -0.359])
ax.plot(phi, np.arange(8), '--', color=C['ball'], lw=2, label='true, 5° up'); ax.plot(phi + err, np.arange(8), 'o-', color=C['imp'], lw=0.8, label='uncorrected')
ax.invert_yaxis(); ax.set_yticks(range(8)); ax.set_yticklabels([str(i+1) for i in range(8)]); ax.set_ylabel('element'); ax.set_xlabel('phase (rad)')
ax.set_title('Element phase / gain\n-> vertical launch (~2° here)', fontsize=9.5); ax.legend(fontsize=7.5, frameon=False, loc='lower left')
ax = axs[1]
ax.plot([0, 3], [0, 0], color=C['ball'], lw=2, label='real path'); a = math.radians(8)
ax.plot([0, 3*math.cos(a)], [0, 3*math.sin(a)], '--', color=C['imp'], lw=2, label='with offset')
ax.plot(0, 0, 's', color=C['gray'], ms=9); ax.plot(1.6, 0, 'o', color=C['gray'], ms=6)
ax.set_xlabel('downrange (m)'); ax.set_ylabel('sideways (m)'); ax.set_ylim(-0.3, 0.7); ax.set_title('Azimuth offset\n-> horizontal launch, club path', fontsize=9.5); ax.legend(fontsize=7.5, frameon=False, loc='upper left')
ax = axs[2]
ax.axhline(0, color=C['gray'], lw=1); ax.plot(0, 0.15, 's', color=C['gray'], ms=9)
for ang, col, ls, lab in ((15, C['ball'], '-', 'true launch'), (21, C['imp'], '--', 'tilt off by 6°')):
    t = math.radians(ang); ax.plot([1.6, 3.2], [0.02, 0.02 + 1.6*math.tan(t)], ls, color=col, lw=2, label=lab)
ax.plot(1.6, 0.02, 'o', color=C['gray'], ms=6); ax.set_ylim(-0.1, 0.8); ax.set_xlabel('downrange (m)'); ax.set_ylabel('height (m)')
ax.set_title('Tilt\n-> launch angle 1:1', fontsize=9.5); ax.legend(fontsize=7.5, frameon=False, loc='upper left')
ax = axs[3]
bw = 6/128*1000
ax.axhline(0, color=C['gray'], lw=1)
for k in range(-3, 5): ax.plot([k*bw, k*bw], [-0.05, 0.05], color=C['gray'], lw=1)
ax.plot(0, 0, 'o', color=C['ball'], ms=9, label='true range'); ax.plot(66, 0, 'o', color=C['imp'], ms=8, label='measured')
ax.annotate('', xy=(66, -0.15), xytext=(0, -0.15), arrowprops=dict(arrowstyle='<->', color='#2C2C2A')); ax.text(33, -0.27, 'bias ≈ 66 mm', ha='center', fontsize=8.5)
ax.set_ylim(-0.4, 0.4); ax.set_yticks([]); ax.set_xlabel('mm along the beam (ticks: 1 bin)'); ax.set_title('Range bias\n-> board positions', fontsize=9.5); ax.legend(fontsize=7.5, frameon=False, loc='upper left')
ax = axs[4]
x = np.array([0.7, 0.95, 1.2, 1.45]); y = 0.364*x
ax.axhline(-0.03, color=C['gray'], lw=1); ax.plot(x, y, 'o', color=C['gray'], ms=5, label='ball points')
ax.plot([0, 1.55], [0, 0.364*1.55], color=C['ball'], lw=2, label='true anchor fit')
ax.plot([0, 1.55], [0.24, 0.24 + (0.364*1.45 - 0.24)/1.45*1.55], '--', color=C['imp'], lw=2, label='anchor off by Δh')
ax.set_xlabel('downrange from the tee (m)'); ax.set_ylabel('height (m)'); ax.set_title('Radar height\n-> tee anchor, launch slope', fontsize=9.5); ax.legend(fontsize=7.5, frameon=False, loc='upper left')
fig.tight_layout(); save(fig, 'calibration-effects')

# I where launch numbers on the shot come from
fig, ax = plt.subplots(figsize=(10, 4.6)); ax.axis('off'); ax.set_xlim(0, 10); ax.set_ylim(0, 4.6)
srcs = [(3.6, 'IWR board ball fit', 'launch V/H, club path', C['ball']), (2.55, 'Camera (if enabled)', 'horizontal launch', C['ball']),
        (1.5, 'OPS243', 'ball/club speed, spin', C['ball']), (0.45, 'Host LCMF / TX2 proxy', '--debug readback', C['gray'])]
for y, t, s, col in srcs: box(ax, 0.2, y, 3.0, 0.8, t, s, col)
box(ax, 6.6, 1.9, 3.1, 1.2, 'Shot on screen', 'what the player sees', C['pre'])
for y in (3.6, 2.55, 1.5): arrow(ax, 3.22, y + 0.4, 6.58, 2.5)
ax.annotate('', xy=(4.6, 0.85), xytext=(3.22, 0.85), arrowprops=dict(arrowstyle='->', color='#888780', lw=1, ls='--'))
ax.text(4.7, 0.85, 'log only, never on the shot', va='center', fontsize=8.5, color='#5F5E5A')
ax.text(6.6, 1.55, 'No valid board launch:\nV = estimate from club and speed\nH = left empty on purpose', fontsize=8.5, color=C['imp'], va='top')
ax.text(3.35, 4.25, 'board tracker follows the club on most shots: 9 of 86 right', fontsize=8.5, color=C['imp'])
save(fig, 'shot-metric-sources')

# J the impact -> OPS freeze chain and where to measure it
fig, ax = plt.subplots(figsize=(10, 3.6)); ax.axis('off'); ax.set_xlim(0, 10); ax.set_ylim(0, 3.6)
steps = [('Impact', 'refined impact fit', C['gray']), ('Rule fires', '65/67 within 2 ms', C['ball']), ('Board -> Pi', 'UART notice', C['imp']),
         ('Pi sends S!', 'parse + write', C['imp']), ('OPS freezes', '0.17 ms measured', C['ball'])]
for i, (t, s, col) in enumerate(steps):
    box(ax, 0.1 + i*2.0, 1.6, 1.7, 1.0, t, s, col)
    if i: arrow(ax, 0.1 + i*2.0 - 0.28, 2.1, 0.1 + i*2.0 - 0.02, 2.1)
ax.plot([4.1, 4.1, 7.8, 7.8], [2.75, 2.9, 2.9, 2.75], color=C['imp'], lw=1)
ax.text(5.95, 3.05, "not measured yet: board fire -> S! (measure with the OPS's own trigger off)", ha='center', fontsize=8.5, color=C['imp'])
taps = [(0.95, 'board log:\nimpact fit t'), (4.95, 'Pi: time the\nnotice arrives'), (6.95, 'Pi: time S!\nis written'), (8.95, 'gpiomon on\nOPS J3 pin 1')]
for x, t in taps:
    ax.plot([x, x], [1.55, 1.05], color='#5F5E5A', lw=0.8, ls=':'); ax.text(x, 0.95, t, ha='center', va='top', fontsize=8)
ax.text(0.1, 0.12, 'measure these four timestamps per shot to split the delay', fontsize=8.5, color='#5F5E5A')
save(fig, 'trigger-delay-chain')

# K data coverage
# The sets shared in #383 (dump counts from its table; frame period read from the dump headers).
cols = ['2 ms\ndefault', 'reference\nmonitor', 'tee at\n1.8-2.0 m', 'non-shots', 'fire\nrecord', 'misses\nvisible', 'distance\nsweep', 'adaptive\n2 ms']
rows = [('Repo recordings, Aug-Sep (sound, 83)', [0.5, 0.5, 0.5, 0.5, 0, 1, 0, 0]),
        ('Hugo, studio, 1 Nov (124)', [1, 1, 0, 1, 0, 0, 0, 0]),
        ('Robinante, range, 27 Nov (93)', [1, 0.5, 1, 1, 0, 0, 0, 0]),
        ('Max, range, 3 Dec (60)', [1, 0, 1, 1, 0, 0, 1, 0]),
        ('Mathijs, range, 4 Dec (115)', [1, 0, 1, 1, 0, 0, 0, 0]),
        ('Swisscanuck, studio, 10 Dec (26)', [1, 1, 0, 0.5, 1, 0, 0, 0]),
        ('meiguopiwang, range, 11 Dec (97)', [1, 0, 1, 1, 1, 0, 0, 0]),
        ('Cobae, garage, 15 Dec (17)', [1, 0, 0, 0.5, 1, 0.5, 0, 0]),
        ('Hugo, studio, 25 Dec (108)', [1, 1, 1, 1, 1, 0.5, 0.5, 0]),
        ('Needed next', [1, 1, 1, 1, 1, 1, 1, 1])]
M = np.array([r[1] for r in rows])
fig, ax = plt.subplots(figsize=(10, 5.6))
cmap = matplotlib.colors.ListedColormap(['#F7C1C1', '#FAC775', '#97C459'])
ax.imshow(M, cmap=cmap, vmin=0, vmax=1, aspect='auto')
for i in range(M.shape[0]):
    for j in range(M.shape[1]):
        ax.text(j, i, {0: 'no', 0.5: 'partly', 1: 'yes'}[M[i, j]], ha='center', va='center', fontsize=8.5)
ax.set_xticks(range(len(cols))); ax.set_xticklabels(cols, fontsize=8.5); ax.xaxis.tick_top()
ax.set_yticks(range(len(rows))); ax.set_yticklabels([r[0] for r in rows], fontsize=8.5)
ax.axhline(len(rows) - 1.5, color='white', lw=4)
for s in ax.spines.values(): s.set_visible(False)
ax.tick_params(length=0)
save(fig, 'data-coverage')

# K2 firmware 1.0.7's fire rules against the rules before, replayed on the nine shared sets.
# (fires with a ball before, with 1.0.7, captures with a ball; the same three without a known ball)
# From the replay recheck of 2026-12-26: 715 captures, cold replay at each session's settings.
rule_sets = [('Sound-frozen, Aug-Sep', 54, 53, 71, 0, 0, 5), ('Hugo, studio, 1 Nov', 38, 34, 40, 27, 10, 84),
             ('Robinante, range, 27 Nov', 22, 20, 36, 17, 5, 57), ('Max, range, 3 Dec', 28, 26, 29, 6, 3, 31),
             ('Mathijs, range, 4 Dec', 34, 28, 36, 29, 9, 79), ('Swisscanuck, studio, 10 Dec', 22, 19, 22, 0, 0, 4),
             ('meiguopiwang, range, 11 Dec', 47, 35, 59, 11, 1, 37), ('Cobae, garage, 15 Dec', 12, 11, 13, 4, 3, 4),
             ('Hugo, studio, 25 Dec', 35, 31, 38, 35, 15, 70)]
fig, axes = plt.subplots(1, 2, figsize=(10.5, 5.2), sharey=True)
for ax, (first, title) in zip(axes, [(1, 'Captures with a ball that fire\n(more is better)'), (4, 'Captures without a known ball that fire\n(fewer is better)')]):
    for i, row in enumerate(rule_sets):
        y = len(rule_sets) - 1 - i
        before, now, total = row[first], row[first + 1], row[first + 2]
        ax.barh(y + 0.19, 100*before/total, height=0.34, color=C['gray'], alpha=0.55)
        ax.barh(y - 0.19, 100*now/total, height=0.34, color=C['ops'])
        ax.text(max(before, now)/total*100 + 2, y, f'{before} to {now} of {total}', va='center', fontsize=8.5)
    ax.set_xlim(0, 135); ax.set_xticks([0, 25, 50, 75, 100]); ax.spines['bottom'].set_bounds(0, 100)
    ax.set_xlabel('share of the set that fires in replay (%)', x=0.37); ax.set_title(title, fontsize=9.5, x=0.37)
    ax.tick_params(axis='y', length=0)
axes[0].set_yticks(range(len(rule_sets))); axes[0].set_yticklabels([r[0] for r in reversed(rule_sets)], fontsize=9)
axes[1].legend(handles=[Patch(color=C['gray'], alpha=0.55, label='rules before 1.0.7'), Patch(color=C['ops'], label='firmware 1.0.7')], fontsize=8.5, frameon=False, loc='lower right')
fig.tight_layout()
save(fig, 'rules-1-0-7-per-set')

# L roadmap
fig, ax = plt.subplots(figsize=(11, 4.8)); ax.axis('off'); ax.set_xlim(0, 11); ax.set_ylim(0, 4.8)
for x, t in ((0.2, 'Now'), (3.9, 'Next'), (7.6, 'Later')): ax.text(x, 4.55, t, fontsize=11, weight='bold')
B = {}
def node(key, x, y, t, s, col): box(ax, x, y, 3.0, 0.75, t, s, col); B[key] = (x, y)
node('delay', 0.2, 3.5, 'Measure board -> S!', 'four timestamps', C['imp'])
node('fire', 0.2, 2.45, 'Fire record (fw 1.0.5)', 'done: why it fired', C['imp'])
node('tee', 0.2, 1.4, 'Tee from the radar', 'tee_scan / follow', C['imp'])
node('data', 0.2, 0.35, 'Capture sharing', '--debug, taped tee, manifest', C['pre'])
node('sweet', 3.9, 3.5, 'Choose S#', 'from the measured delay', C['imp'])
node('test', 3.9, 2.45, 'Replay test = kiosk', 'both corpora, margins', C['pre'])
node('line', 3.9, 1.4, 'Ball line on the board', 'done in fw 1.0.6, not board-tested', C['ball'])
node('sweep', 3.9, 0.35, 'Distance sweep', '1.7 / 1.8 / 2.0 / 2.3 m', C['pre'])
node('tune', 7.6, 2.45, 'Tune offset + SNR', 'real and false fires', C['imp'])
node('angles', 7.6, 1.4, 'Per-point angles', 'element calibration', C['ball'])
node('adapt', 7.6, 3.5, 'Adaptive 2 ms', 'soak, then compare', C['ball'])
node('defaults', 7.6, 0.35, 'Standard defaults', 'tee from the benchmark', C['pre'])
def link(a, b):
    xa, ya = B[a]; xb, yb = B[b]; arrow(ax, xa + 3.0, ya + 0.375, xb - 0.03, yb + 0.375)
for a, b in (('delay', 'sweet'), ('fire', 'test'), ('data', 'test'), ('test', 'tune'), ('line', 'angles'), ('sweep', 'defaults'), ('data', 'sweep'), ('sweet', 'adapt')):
    link(a, b)
xa, ya = B['tee']; xb, yb = B['tune']
ax.plot([xa + 3.0, 3.55, 3.55, 7.3, 7.3], [ya + 0.375, ya + 0.375, 2.3, 2.3, 2.3], color='#5F5E5A', lw=1)
arrow(ax, 7.3, 2.3, 7.58, 2.6)
save(fig, 'roadmap')

from matplotlib.patches import Rectangle
# M per-frame pipeline of the self-trigger
fig, ax = plt.subplots(figsize=(11, 5.0)); ax.axis('off'); ax.set_xlim(0, 11); ax.set_ylim(0, 5.0)
row1 = [('Frame done', '36 chirps, all RX', C['gray']), ('Burst MTI', 'loop mean removed:\nball and room vanish', C['pre']),
        ('Scan plan', '<= 29 bins around\nthe tee band', C['pre']), ('Score bins', 'energy, strongest loop,\nlag-1 Doppler', C['pre'])]
row2 = [('Floor x SNR', 'running median of\nwatched bins', C['pre']), ('Targets', 'outside the tee band,\nsub-bin peak', C['pre']),
        ('Club track', 'predicts through\nstanding returns', C['club']), ('Fire rules', 'crossing / end /\nball leaves', C['imp'])]
for i, (t, s, c) in enumerate(row1):
    box(ax, 0.2 + i*2.7, 3.3, 2.3, 1.3, t, s, c)
    if i: arrow(ax, 0.2 + i*2.7 - 0.38, 3.95, 0.2 + i*2.7 - 0.02, 3.95)
for i, (t, s, c) in enumerate(row2):
    box(ax, 0.2 + i*2.7, 1.1, 2.3, 1.3, t, s, c)
    if i: arrow(ax, 0.2 + i*2.7 - 0.38, 1.75, 0.2 + i*2.7 - 0.02, 1.75)
ax.plot([9.45, 9.45, 1.35, 1.35], [3.28, 2.85, 2.85, 2.42], color='#5F5E5A', lw=1); arrow(ax, 1.35, 2.5, 1.35, 2.42)
ax.text(0.2, 0.55, 'Every frame (every 2 ms on the default). Fire = freeze request + "Triggered" -> the Pi sends S! to the OPS.', fontsize=9, color='#5F5E5A')
ax.text(0.2, 0.15, 'Source: docs/development/firmware.md "Onboard Self-Trigger", iwr6843-firmware-architecture.md 6.2', fontsize=8, color='#888780')
save(fig, 'self-trigger-pipeline')

# N range layout around the ball
fig, ax = plt.subplots(figsize=(11, 3.4))
ball = 0
spans = [(-16, -3, 'approach scan (16 bins)', C['club'], 0.75), (-3, 3, 'tee band (6 bins)\ntargets dropped', '#888780', 0.75),
         (3, 13, 'ball-leave stretch (10 bins)', C['ball'], 0.75)]
for a, b, lab, col, y in spans:
    ax.add_patch(Rectangle((a, y - 0.22), b - a, 0.44, fc=col + '33', ec=col)); ax.text((a + b)/2, y, lab, ha='center', va='center', fontsize=8.5)
ax.add_patch(Rectangle((-12, 0.05), 15, 0.3, fc=C['imp'] + '22', ec=C['imp'])); ax.text(-4.5, 0.2, 'trigger region: 12 bins short (0.56 m) .. 3 bins past', ha='center', va='center', fontsize=8.5)
ax.axvline(0, color=C['ball'], lw=1.5); ax.text(0.2, 1.22, 'destination bin (watched bin;\nkiosk: 2 bins past the tee)', fontsize=8.5, color=C['ball'])
ax.axvline(-8.5, color=C['imp'], ls='--', lw=1); ax.text(-8.4, 1.22, "end rule: approach ends\nwithin 0.40 m (8.5 bins)", fontsize=8, color=C['imp'])
ax.set_xlim(-18, 15); ax.set_ylim(0, 1.55); ax.set_yticks([])
ax.set_xlabel('range bins relative to the destination (1 bin = 4.69 cm; radar to the left, flight to the right)')
for s in ('left',): ax.spines[s].set_visible(False)
save(fig, 'self-trigger-range-layout')

# O the three fire rules on range-time
fig, axs = plt.subplots(1, 3, figsize=(13, 3.9), sharey=True)
def base(ax, title):
    ax.axhspan(-3, 3, color='#F1EFE8'); ax.axhline(0, color=C['ball'], ls=':', lw=1)
    ax.set_title(title, fontsize=9.5); ax.set_xlabel('frame'); ax.set_xlim(-8, 6); ax.set_ylim(-16, 14)
ax = axs[0]; base(ax, 'Crossing: club-in line reaches\nthe ball\'s range within 4 ms')
f = np.array([-7, -6, -5, -4, -3]); r = -15 + 3*(f + 7)
ax.plot(f, r, 'o', color=C['club']); ff = np.linspace(-7, 0, 20); ax.plot(ff, -15 + 3*(ff + 7) - 6 + 6, '--', color=C['club'])
ax.plot(-2, 0, '*', color=C['imp'], ms=15); ax.text(-1.6, 1.2, 'fires', color=C['imp'], fontsize=8.5)
ax.set_ylabel('range bins vs the destination')
ax = axs[1]; base(ax, 'End: approach (>= 20 m/s) stops\ntaking points within 0.40 m')
f = np.array([-7, -6, -5, -4]); r = -16 + 2.6*(f + 7)
ax.plot(f, r, 'o', color=C['club']); ax.axhline(-8.5, color=C['imp'], ls='--', lw=1)
ax.plot(-3, r[-1], 'x', color='#888780', ms=9); ax.text(-2.6, r[-1] - 4.5, 'no point:\nmerged with ball', fontsize=8)
ax.plot(-4, r[-1], '*', color=C['imp'], ms=15); ax.text(-6.5, r[-1] + 1.5, 'fires, dated to\nthe last point', color=C['imp'], fontsize=8.5)
ax = axs[2]; base(ax, 'Ball leaves (fallback): first return\nbeyond the band stepping out 22-90 m/s')
ax.plot([-6, -5], [-12, -9], 'o', color=C['club'], alpha=0.5)
ax.plot([0, 1], [4, 7], 'o', color=C['ball']); ax.annotate('', xy=(1, 7), xytext=(0, 4), arrowprops=dict(arrowstyle='->', color=C['ball']))
ax.plot([-1, 0], [1, 4], ':', color=C['ball']); ax.plot(-1, 0, '*', color=C['imp'], ms=15)
ax.text(1.3, 7.5, 'fires when seen\nagain in 2 of 3\nframes; dated back\nto the band', fontsize=8, color=C['imp'])
ax.text(-7.6, 11.5, 'armed only for 10 frames after\nthe club came within 10 bins', fontsize=8, color='#5F5E5A')
fig.tight_layout(); save(fig, 'self-trigger-rules')

# P guards against false fires
fig, ax = plt.subplots(figsize=(11, 3.6)); ax.axis('off'); ax.set_xlim(0, 11); ax.set_ylim(0, 3.6)
rows = [('Walking up to the ball', 'range rate: a bin every few frames vs a club\'s 2-3 bins per frame'),
        ('Backswing crossing', 'club-in fit needs >= 17 m/s; end rule needs >= 20 m/s (backswings ~17)'),
        ('Top of the backswing', 'a release (two points in one bin) does not end the approach'),
        ('Hands and body at the tee', 'tee band drops targets there; acquisition prefers Doppler >= 1 m/s'),
        ('Clutter beyond the band', 'leave rule armed only just after the club reached the band; own 6x median')]
ax.text(0.2, 3.35, 'What could fire it', fontsize=10, weight='bold'); ax.text(3.6, 3.35, 'What stops it', fontsize=10, weight='bold')
for i, (a, b) in enumerate(rows):
    y = 2.8 - i*0.6
    ax.add_patch(Rectangle((0.15, y - 0.24), 10.7, 0.48, fc='#F1EFE8' if i % 2 == 0 else 'white', ec='none'))
    ax.text(0.25, y, a, va='center', fontsize=9, color=C['imp']); ax.text(3.6, y, b, va='center', fontsize=9)
save(fig, 'self-trigger-guards')

# Q after the fire
fig, ax = plt.subplots(figsize=(11, 3.9)); ax.axis('off'); ax.set_xlim(0, 11); ax.set_ylim(0, 3.9)
states = ['WAITING\nFOR BALL', 'READY', 'CLUB\nACQUIRE', 'CLUB\nTRACK', 'IMPACT', 'BALL\nTRACK', 'SOLVE', 'RESULT']
for i, s in enumerate(states):
    col = C['imp'] if s == 'IMPACT' else (C['club'] if 'CLUB' in s else (C['ball'] if 'BALL' in s and 'WAITING' not in s else C['gray']))
    ax.add_patch(FancyBboxPatch((0.15 + i*1.35, 2.55), 1.15, 0.8, boxstyle='round,pad=0.02,rounding_size=0.08', fc=col + '22', ec=col))
    ax.text(0.15 + i*1.35 + 0.575, 2.95, s, ha='center', va='center', fontsize=8.5, weight='bold')
    if i: arrow(ax, 0.15 + i*1.35 - 0.19, 2.95, 0.15 + i*1.35 - 0.01, 2.95)
steps = ['1. freeze request (HWA stops after the post tail)', '2. "Triggered" queued first -> Pi sends S!',
         '3. drain the club angle queue, redo the delivery', '4. shot machine: IMPACT freezes origin, club, delivery',
         '5. ball tracker armed at the ball\'s bin (leave fire seeds it)', '6. post frames fill; at RESULT the impact fit refines t']
for i, s in enumerate(steps):
    ax.text(0.2 + (i % 2)*5.5, 1.9 - (i // 2)*0.55, s, fontsize=9)
ax.text(0.2, 0.15, 'Steps 3-6 run after the freeze request, so they add no fire latency.', fontsize=8.5, color='#5F5E5A')
save(fig, 'self-trigger-after-fire')

SEP = 10*BW; NEAR = (-4*BW, 48*BW); LATE = (22*BW, 74*BW)
def frames(period, imp, ball, v, jump=True):
    n = 0
    for k in range(imp + ball):
        x = v*(k + 0.5)*period/1000
        lo, hi = LATE if (jump and k >= imp + ball//2) else NEAR
        n += (x >= SEP and lo <= x <= hi)
    return n

# R the late-window jump on the wide 2 ms profile, with Robin's Run F shots
fig, ax = plt.subplots(figsize=(10, 4.4))
P = 2.0; pre = 9
for k in range(24):
    t0 = (k - pre)*P
    if k < pre: lo, hi, col = -0.94 + 1.88 - 1.88, None, None
    if k >= pre:
        lo, hi = (LATE if k >= pre + 7 + 4 else NEAR)
        ax.add_patch(Rectangle((t0, lo), P*0.92, hi - lo, fc=(C['imp'] if k >= pre + 11 else C['pre']) + '22', ec='none'))
ax.axvline((pre + 11 - pre)*P, color=C['imp'], ls='--', lw=1); ax.text(22.4, 3.3, 'frame 20: window jumps\n+26 bins (to tee + 1.03 m)', color=C['imp'], fontsize=8.5)
for mph, col, lab in ((72.7, C['gray'], '72.7 mph (OF shot 12)'), (80.2, C['club'], '80.2 mph (OF shot 13)'), (104.4, C['ball'], '104.4 mph (OF shot 10)')):
    v = mph*0.44704; t = np.linspace(0, 30, 100); ax.plot(t, v*t/1000, color=col, lw=2, label=lab)
ax.axhline(SEP, color='#888780', ls=':', lw=1); ax.text(0.5, SEP + 0.05, 'ball separates from the club (~10 bins)', fontsize=8, color='#5F5E5A')
ax.set_xlim(0, 30); ax.set_ylim(-0.3, 3.6); ax.set_xlabel('ms after impact (wide 2 ms: impact frames 9-15, ball frames 16-23)')
ax.set_ylabel('ball distance past the tee (m)'); ax.legend(fontsize=8.5, frameon=False, loc='upper left')
ax.text(1, 2.6, 'shaded: the range window kept\nin each frame', fontsize=8, color='#5F5E5A')
save(fig, 'late-window-cut')

# S ball frames per club, with and without the jump
clubs = [('Driver\n~61 m/s', 61), ('7-iron\n~43 m/s', 43), ('Wedge\n~31 m/s', 31), ('Chip\n~15 m/s', 15)]
cfgs = [('Wide 2 ms, kiosk (jump)', 2, 7, 8, True, C['gray']), ('Wide 2 ms, no jump', 2, 7, 8, False, C['pre']),
        ('Adaptive 2 ms, kiosk (jump)', 2, 7, 33, True, '#5DCAA5'), ('Adaptive 2 ms, no jump', 2, 7, 33, False, C['ball'])]
fig, ax = plt.subplots(figsize=(10, 3.9))
x = np.arange(len(clubs)); w = 0.2
for i, (name, p, imp, ball, jump, col) in enumerate(cfgs):
    vals = [frames(p, imp, ball, v, jump) for _, v in clubs]
    bars = ax.bar(x + (i - 1.5)*w, vals, w, color=col, label=name)
    for b, v in zip(bars, vals): ax.text(b.get_x() + b.get_width()/2, v + 0.4, str(v), ha='center', fontsize=8)
ax.set_xticks(x); ax.set_xticklabels([c[0] for c in clubs]); ax.set_ylabel('frames with the ball\nseparated and in the window')
ax.legend(fontsize=8.5, frameon=False, ncol=2, loc='upper right'); ax.set_ylim(0, 42)
save(fig, 'ball-track-time-per-club')

# T dest-bin sweep on Max's 11 good captures
d = json.load(open(DATA + 'maxbatch.json'))
good = [r for r in d if r['file'][17:19] == '16']
dests = ['41', '43', '44', '45', '46', '47']
fired = [sum(r[k]['fired'] is not None for r in good) for k in dests]
speed = [sum(bool(r[k]['launch']) for r in good) for k in dests]
vla = [sum(bool(r[k]['launch']) and r[k]['launch']['vla_deg'] is not None for r in good) for k in dests]
fig, ax = plt.subplots(figsize=(10, 3.6))
x = np.arange(len(dests)); w = 0.26
for off, vals, col, lab in ((-w, fired, C['imp'], 'replay fires'), (0, speed, C['pre'], 'ball speed from the board'), (w, vla, C['ball'], 'launch angle (VLA) from the board')):
    bars = ax.bar(x + off, vals, w, color=col, label=lab)
    for b, v in zip(bars, vals): ax.text(b.get_x() + b.get_width()/2, v + 0.15, str(v), ha='center', fontsize=8.5)
ax.set_xticks(x); ax.set_xticklabels([f'tee {int(k) - 41:+d}' + (' (live 0.35 m)' if k == '46' else ' (kiosk 0.2 m)' if k == '43' else '') for k in dests], fontsize=8.5)
ax.set_ylabel('of 11 shots'); ax.set_ylim(0, 12.5); ax.legend(fontsize=8.5, frameon=False, ncol=3, loc='upper left')
ax.set_xlabel('destination bin (tee bin 41 = 1.9 m tape)')
save(fig, 'max-dest-sweep')

o = json.load(open(DATA + 'static_scan.json'))
# U static returns around the tee on Max's shots
bins = np.arange(38, 53)
rel = []
for name, d in o.items():
    b0 = d['bin0']; prof = np.array([np.nan if d['static'][b - b0] is None else d['static'][b - b0] for b in bins])
    rel.append(prof - np.nanmax(prof))
rel = np.array(rel)
first = [d['ball_points'][0][1] for d in o.values() if d['ball_points']]
fig, ax = plt.subplots(figsize=(10, 4.2))
for r in rel: ax.plot(bins, r, color='#B4B2A9', lw=0.8)
ax.plot(bins, np.nanmedian(rel, axis=0), color=C['text'], lw=2, label='median of 11 shots')
ax.axvline(41, color=C['pre'], ls='--', lw=1); ax.text(41.1, 1.5, 'tee bin from\n1.9 m tape', fontsize=8.5, color=C['pre'])
ax.axvspan(43.5, 44.5, color=C['ball'], alpha=0.15); ax.text(43.6, -33, 'ball?\naz +4..+8°\nel ≈ -10°', fontsize=8, color=C['ball'])
ax.axvspan(46.5, 50.5, color=C['imp'], alpha=0.10); ax.text(46.7, -33, 'strongest static return: golfer\naz -6..-45° (to the side)\nel mostly +15..+25° (above)', fontsize=8, color=C['imp'])
for b in first: ax.plot(b, 2.2, 'v', color=C['imp'], ms=7)
ax.text(51.2, 2.0, "board's first\nball point", fontsize=8, color=C['imp'], va='center')
ax.set_xlim(38, 53); ax.set_ylim(-36, 5); ax.set_xlabel('range bin (1 bin = 4.69 cm)'); ax.set_ylabel('static power vs the peak (dB)')
ax.legend(fontsize=8.5, frameon=False, loc='lower left')
save(fig, 'max-static-returns')

# V angled points needed
N = np.arange(2, 61)
fig, ax = plt.subplots(figsize=(10, 3.8))
for sp, col in ((12, C['imp']), (8, C['club']), (6, C['ball'])):
    ax.plot(N, sp/np.sqrt(N), color=col, lw=2, label=f'{sp}° per point' + (' (measured 2026-09-29)' if sp == 12 else ''))
ax.axhline(4, color=C['text'], ls='--', lw=1); ax.text(45, 4.2, "board's limit: above 4° = 'uncertain'", fontsize=8.5)
ax.axvline(4, color='#888780', ls=':', lw=1); ax.text(4.3, 9.5, 'min 4 angled\npoints to try', fontsize=8, color='#5F5E5A')
ax.axvspan(2, 11, color=C['pre'], alpha=0.08); ax.text(6, 0.6, 'wide 2 ms: up to ~11', fontsize=8.5, color=C['pre'])
ax.axvspan(13, 35, color=C['ball'], alpha=0.08); ax.text(18, 0.6, 'adaptive 2 ms: ~13-35', fontsize=8.5, color=C['ball'])
ax.set_xlabel('ball points with valid angles'); ax.set_ylabel('launch direction noise (°)\nlower bound'); ax.set_ylim(0, 10.5); ax.set_xlim(2, 60)
ax.legend(fontsize=8.5, frameon=False, loc='upper right')
save(fig, 'angle-points-needed')
print('ok')
