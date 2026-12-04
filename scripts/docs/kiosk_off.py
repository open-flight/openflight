"""Replay the reviewed labelled swings in tests/radar/recordings at the kiosk's
trigger bin shifted by N bins (0 = the replay test's 2 bins short of the ball,
4 = the kiosk default +0.2 m). Usage: python kiosk_off.py <repo root> <N> [out dir]
"""
import sys, json
root = sys.argv[1]; shift = int(sys.argv[2])
sys.path.insert(0, root + '/src'); sys.path.insert(0, root + '/tests')
from dataclasses import replace
import test_iwr6843_labelled_replay as t
from openflight.iwr6843 import firmware_replay as fr
from openflight.iwr6843.dump import parse_header
res = []
for path, config, labels in t._RECORDINGS:
    if not labels.ball: continue
    raw = path.read_bytes(); launch = labels.ball[0]
    kc = t._kiosk_config(config, int(round(launch.range_bin)))
    kc = replace(kc, tee_bin=kc.tee_bin + shift)
    r = fr.replay_dump(raw, kc)
    p = parse_header(raw)['frame_period_us'] / 1000
    res.append(dict(offset=None if r.fired_frame is None else (r.fired_frame - launch.frame) * p,
                    leave=r.fired_frame is not None and r.leave_frame == r.fired_frame, period=p))
import os
out_dir = sys.argv[3] if len(sys.argv) > 3 else os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
json.dump(res, open(os.path.join(out_dir, f'kiosk_shift{shift}.json'), 'w'))
offs = [x['offset'] for x in res]
print(shift, 'n', len(res), 'never', sum(o is None for o in offs), 'leave', sum(x['leave'] for x in res),
      'range', min(o for o in offs if o is not None), max(o for o in offs if o is not None))
