/**
 * What the debug panel's "i" buttons open: for each "Last shot" row and each
 * radar's settings, how to read it and how the thing behind it works.
 *
 * `reading` is this panel's own wording and follows debug_diagnostics.py.
 * `docs` is the documentation: every quote is a sentence taken word for word
 * from the page and section it names, and every figure is the SVG that
 * section embeds (SVG, or a screenshot), bundled straight from docs/assets. debugInfoTopics.test.ts
 * fails when a page, heading, quote or figure is no longer in the docs, so
 * the panel cannot drift from them unnoticed.
 */
import angledPointsNeeded from '../../../docs/assets/angle-points-needed.svg';
import ballTrackerVsLine from '../../../docs/assets/ball-tracker-vs-line.svg';
import captureModesTimeline from '../../../docs/assets/capture-modes-timeline.svg';
import distanceTradeoffs from '../../../docs/assets/distance-tradeoffs.svg';
import dumpViewerGoodReplay from '../../../docs/assets/dump-viewer-label-good.png';
import realSwingRangeTime from '../../../docs/assets/real-swing-range-time.svg';
import selfTriggerPipeline from '../../../docs/assets/self-trigger-pipeline.svg';
import selfTriggerRangeLayout from '../../../docs/assets/self-trigger-range-layout.svg';
import selfTriggerRules from '../../../docs/assets/self-trigger-rules.svg';
import shotMetricSources from '../../../docs/assets/shot-metric-sources.svg';
import triggerChains from '../../../docs/assets/trigger-chains.svg';
import triggerTimingBudget from '../../../docs/assets/trigger-timing-budget.svg';
import { IWR6843_NAME, IWR6843_SHORT_NAME, OPS243_NAME } from './radarNames';

export interface DocFigure {
  /** The bundled image's URL. */
  src: string;
  /** Its file name in docs/assets. */
  file: string;
  /** The figure's alt text in the docs page. */
  alt: string;
}

/** One section of a docs page: what it says and the figures it embeds. */
export interface DocExcerpt {
  /** The page's title (its H1). */
  page: string;
  /** The page's path in the repository. */
  path: string;
  /** The section's heading. */
  heading: string;
  /** Sentences from that section, word for word (markdown marks dropped). */
  quotes: string[];
  figures: DocFigure[];
}

export interface InfoTopic {
  title: string;
  /** How to read the row or the settings in the panel. */
  reading: string[];
  docs: DocExcerpt[];
}

const IWR_PAGE = { page: 'How the IWR6843 Works', path: 'docs/how-it-works/iwr6843.md' };
const FIRMWARE_PAGE = { page: 'IWR6843 Firmware Developer Guide', path: 'docs/development/firmware.md' };
const ROLLING_BUFFER_PAGE = {
  page: 'Rolling Buffer Capture and Spin Detection',
  path: 'docs/how-it-works/rolling-buffer.md',
};
const OVERVIEW_PAGE = { page: 'Overview', path: 'docs/get-started/overview.md' };
const DUMP_VIEWER_PAGE = { page: 'Dump Viewer and Labelling', path: 'docs/iwr6843/dump-viewer.md' };

const SHOT_METRIC_SOURCES: DocFigure = {
  src: shotMetricSources,
  file: 'shot-metric-sources.svg',
  alt: 'Where the numbers on the shot come from',
};

const RANGE_LAYOUT: DocFigure = {
  src: selfTriggerRangeLayout,
  file: 'self-trigger-range-layout.svg',
  alt: 'Where it looks, in range',
};

/** The "Last shot" rows, by the row key the server sends. */
export const SHOT_ROW_TOPICS: Record<string, InfoTopic> = {
  trigger_timing: {
    title: 'Trigger timing',
    reading: [
      'Where the OPS243-A found impact in its buffer, against the trigger that froze that buffer.',
      'OK, on time: impact came before the trigger, or less than 20 ms after it.',
      'BAD, early: impact came 20 ms or more after the trigger. The trigger fired before the ball was hit, so less of the ball is in the buffer.',
      'CHECK, no impact found: the jump from club speed to ball speed was not found in the buffer, so there is nothing to time the trigger against.',
    ],
    docs: [
      {
        ...IWR_PAGE,
        heading: 'How late the trigger can be',
        quotes: [
          'The OPS processing needs ~34 ms of data before the ball. With S#16 (68 ms before S!) the freeze can come up to 34 ms after impact; with S#10 (42.7 ms) only 9 ms.',
          "The IWR's wide 2 ms ring keeps 18 ms before the fire, so a fire more than 18 ms after impact loses the impact itself.",
        ],
        figures: [{ src: triggerTimingBudget, file: 'trigger-timing-budget.svg', alt: 'Timing budget after impact' }],
      },
    ],
  },
  fire_rule: {
    title: 'IWR6843 fire rule',
    reading: [
      'Which of the board’s self-trigger rules fired this capture, from its fire record.',
      'OK, range: the club track fired it. The cause is crossing or end.',
      'CHECK, leave: the ball-leave fallback fired because the club was not seen. On 2026-12-25, 15 of its 16 fires were early.',
    ],
    docs: [
      {
        ...IWR_PAGE,
        heading: 'How the self-trigger works',
        quotes: [
          "Crossing: the club-in line, fitted to the track's range points, reaches the destination's range within 4 ms of the current frame.",
          "End: often the crossing never comes, because the club's echo merges with the ball's 3-12 bins short of it. An approach of at least 20 m/s that stops taking points within 0.40 m fires, dated to its last point.",
          'Ball leaves (fallback, when the club was not seen): the first return beyond the band that steps outward at 22-90 m/s, armed only for 10 frames after the club came near the band, starts a candidate. From firmware 1.0.7 it fires once the candidate is seen again further out in 2 of the next 3 frames, a median of 4 frames after launch on the sound-frozen swings.',
        ],
        figures: [{ src: selfTriggerRules, file: 'self-trigger-rules.svg', alt: 'The three fire rules' }, RANGE_LAYOUT],
      },
    ],
  },
  ball_seen: {
    title: 'IWR6843 ball',
    reading: [
      'The board’s no-ball verdict: did anything leave the tee at ball speed?',
      'OK, ball seen: a line leaving the tee scored 3 dB or more.',
      'BAD, no ball seen: the best line scored under 3 dB, or there was no line. A swing with no ball looks like this.',
      'N/A, verdict not ready: the board had not scored the capture when the kiosk asked.',
      'The kiosk only acts on it when started with --iwr6843-no-ball-practice.',
    ],
    docs: [
      {
        ...FIRMWARE_PAGE,
        heading: 'Onboard Self-Trigger',
        quotes: [
          "It runs l3_outward.c (the replay prototype outward_line in C) on the frozen ring: each frame's residual energy from the tee outward, then the best line leaving the tee at 10-90 m/s that reaches 1 m past it, scored by its median excess over each bin's floor. Under 3 dB, or no line, is no_ball=1.",
          'The OPS stays the judge: a no-ball swing is a practice swing only when the OPS ball does not fit (outward_line.ops_ball_fits), that is, when it is fast enough for the radar to have seen (15 m/s and up) and not faster than its club by a smash of 1.0-2.4.',
        ],
        figures: [],
      },
      {
        ...IWR_PAGE,
        heading: 'How the self-trigger decides, on real data',
        quotes: [
          "The club (orange) approaches the ball; the firmware fits the club's line in range and fires when it crosses the ball's range, once the line has four club points. If the club track misses, the ball-leave detector fires when the ball moves off the tee and is seen again further out on the frames after.",
        ],
        figures: [
          { src: realSwingRangeTime, file: 'real-swing-range-time.svg', alt: 'A labelled swing: range over time' },
        ],
      },
    ],
  },
  launch_angle: {
    title: 'Launch angle',
    reading: [
      'Where the vertical launch angle on the shot came from.',
      'OK, IWR board or camera: it was measured.',
      'CHECK, estimated: no measured angle went on the shot, so it is estimated from the club and the ball speed. The line below says why the board’s angle was left off: verdict invalid, angle missing, implausible, or taken from the fallback tee.',
      '“Pi estimator … (logged only)” is the Pi’s own result on a --debug readback. It is logged for comparison and never goes on the shot.',
    ],
    docs: [
      {
        ...IWR_PAGE,
        heading: 'Why launch angles are often missing',
        quotes: [
          "The board's ball fit needs at least 4 points with valid angles to try, and calls the result uncertain above 4°.",
          "This is why a shot can show launch V - and launch H - from the board. The host's TX2 horizontal proxy and LCMF-v1 launch lines are diagnostics for comparison and never go on the shot.",
        ],
        figures: [
          SHOT_METRIC_SOURCES,
          { src: angledPointsNeeded, file: 'angle-points-needed.svg', alt: 'Angled ball points needed' },
        ],
      },
    ],
  },
  board_verdict: {
    title: 'IWR6843 board verdict',
    reading: [
      'The board’s own verdict on the result it worked out, with how many club and ball points it tracked.',
      'OK, valid. CHECK, partial. BAD, invalid: the board’s launch angles and club delivery stay off the shot.',
    ],
    docs: [
      {
        ...FIRMWARE_PAGE,
        heading: 'Club delivery, range impact, ball flight, result',
        quotes: [
          'l3_result.c assembles the versioned result when the machine reaches RESULT: nine measurements (ball speed, vertical and horizontal launch, club speed, path, attack, spin rate, spin axis, impact range) each with value, confidence and flags (valid; measured rather than inferred; radial-only; implausible; the tee stood in for a locked ball), evidence and plausibility flags, and a VALID, PARTIAL or INVALID verdict.',
        ],
        figures: [],
      },
      {
        ...IWR_PAGE,
        heading: 'Why launch angles are often missing',
        quotes: [
          "The board's ball tracker usually follows the club: the ball only separates from the club's echo about 10 bins (0.47 m) past the tee, and the tracker takes the strongest target near the tee, which is the clubhead.",
        ],
        figures: [
          {
            src: ballTrackerVsLine,
            file: 'ball-tracker-vs-line.svg',
            alt: "The board's ball tracker against a line search",
          },
        ],
      },
    ],
  },
  ops_clipping: {
    title: 'OPS243-A clipping',
    reading: [
      'The share of the capture’s I/Q samples at the limit of the OPS243-A’s converter: the echo was too strong for it.',
      'OK under 5 %. CHECK from 5 %. This limit is for display only: nothing in the pipeline acts on it. On 2026-12-25 a typical shot had about 1 % and the worst 37.5 %.',
      'Less clipping: a higher TX power level number (weaker) on the Tuning tab, or the radar further from the tee.',
    ],
    docs: [
      {
        ...ROLLING_BUFFER_PAGE,
        heading: 'Capture pipeline',
        quotes: ['The radar freezes and returns 4,096 I samples and 4,096 Q samples.'],
        figures: [],
      },
      {
        ...IWR_PAGE,
        heading: 'Where to put the radar',
        quotes: [
          "Moving back helps the OPS: the club's echo drops ~2.8 dB from 1.7 to 2.0 m, which is what the OPS team found reduces saturation.",
        ],
        figures: [{ src: distanceTradeoffs, file: 'distance-tradeoffs.svg', alt: 'Distance trade-offs' }],
      },
    ],
  },
  smash: {
    title: 'Smash',
    reading: [
      'Ball speed divided by club speed, before the kiosk hides it.',
      'OK from 0.8 to 1.5.',
      'CHECK above 1.5: the shot shows no smash, because the club speed read low.',
      'BAD outside 0.8 to 1.6: not believable. Doubt both speeds.',
      'N/A, no club speed: there is nothing to divide by.',
    ],
    docs: [
      {
        ...OVERVIEW_PAGE,
        heading: 'What it measures',
        quotes: ['Smash factor and other derived values come from the measured pair.'],
        figures: [],
      },
      {
        ...IWR_PAGE,
        heading: 'Why launch angles are often missing',
        quotes: [],
        figures: [SHOT_METRIC_SOURCES],
      },
    ],
  },
};

/** The "Last shot on the IWR6843" picture. */
export const SHOT_VIEW_TOPIC: InfoTopic = {
  title: `Last shot on the ${IWR6843_SHORT_NAME}`,
  reading: [
    'The dump viewer’s main view for the last shot: range across, time up, and the colour is how much moved in that range bin in that frame. Things that stand still cancel.',
    'Grey rings are the targets the firmware picked out. The green line is what it took for the club, the blue line what it took for the ball.',
    'Those are the firmware’s C code run again on this shot’s dump, on the Pi, after the shot is out. Red diamonds are different: they are the club points the board itself kept when it fired.',
    'The replay sees only the few frames the dump kept, so it is not always what the board did. The “Check” line under the map counts how many of the board’s own club points the replay’s club track goes through: that is how far to trust it on this shot.',
    'It is drawn only when the shot’s dump was read back and saved, which needs --debug.',
  ],
  docs: [
    {
      ...DUMP_VIEWER_PAGE,
      heading: 'What It Shows',
      quotes: [
        'The club (green) comes in to the tee (dashed line), then follows through past it, slower: a steeper line.',
        'The ball (blue) leaves as a long, flat diagonal, out to 4 m in 70 ms.',
        'Red horizontal line: where the replay fired. Yellow: where the board froze its ring.',
      ],
      figures: [
        {
          src: dumpViewerGoodReplay,
          file: 'dump-viewer-label-good.png',
          alt: 'A good replay with its labels on the range × time map',
        },
      ],
    },
    {
      ...DUMP_VIEWER_PAGE,
      heading: 'Read the State Lanes',
      quotes: [
        'The replay starts with an empty club track at the first frame, so it can fire on a different frame from the board.',
      ],
      figures: [],
    },
  ],
};

export const OPS243_SETTINGS_TOPIC: InfoTopic = {
  title: `${OPS243_NAME} settings`,
  reading: [
    'Buffer fired by: what freezes the rolling buffer, the sound trigger or the IWR6843’s self-trigger.',
    'TX power: level 0 is the strongest and 7 the weakest. A lower number is more sensitive and clips sooner.',
    'Min magnitude: filters the radar’s own speed reports. Shots read from the raw buffer do not use it.',
    'Buffer split: S#n, how many of the 32 segments are kept from before the trigger.',
  ],
  docs: [
    {
      ...IWR_PAGE,
      heading: 'Capture modes in time',
      quotes: [
        "The OPS243 rolling buffer is 4096 samples at 30 ksps (~137 ms) in 32 segments of ~4.27 ms. S#n sets how many segments come before the trigger: S#16 is 68 ms before and 68 ms after; the OPS's own hardware trigger uses S#6 (26 / 111 ms).",
      ],
      figures: [
        { src: captureModesTimeline, file: 'capture-modes-timeline.svg', alt: 'Capture modes on a common time axis' },
      ],
    },
    {
      ...IWR_PAGE,
      heading: 'Trigger paths',
      quotes: [
        'The OPS needs ~34 ms of data before the ball, so S#16 (68 ms before) leaves ~34 ms of margin, as long as that step stays short.',
      ],
      figures: [{ src: triggerChains, file: 'trigger-chains.svg', alt: 'Sound, OPS hardware and IWR self-trigger' }],
    },
  ],
};

export const IWR6843_SETTINGS_TOPIC: InfoTopic = {
  title: `${IWR6843_NAME} settings`,
  reading: [
    'Self-trigger: the board fires the capture itself, and the Pi then freezes the OPS243-A.',
    'Trigger SNR: how many times the noise floor a return must be to count. Lower is more sensitive.',
    'Watches: the range bin the trigger is placed around. One bin is 4.69 cm.',
    'Tee distance: the tee tape. Every bin follows from it.',
    'Ball SNR: the same threshold for the board’s ball tracker, set apart from the trigger’s.',
    'These come from the start command. Only the freeze wait, when the OPS243-A freezes this radar, has a slider on the Tuning tab.',
  ],
  docs: [
    {
      ...IWR_PAGE,
      heading: 'How the self-trigger works',
      quotes: [
        'Every frame the board removes everything that stands still (burst MTI: the ball and the room vanish), scores at most 29 bins around the tee, keeps the returns above a running noise floor times the SNR setting, and feeds them to the club track. The fire rules read that track.',
        'Everything is placed around the destination bin: the watched bin from the tee tape (the kiosk puts it 2 bins past the tee), or the locked ball with follow. Inside the 6-bin tee band the club, the ball and the hands merge, so targets there are dropped.',
      ],
      figures: [
        { src: selfTriggerPipeline, file: 'self-trigger-pipeline.svg', alt: 'The self-trigger, every frame' },
        RANGE_LAYOUT,
      ],
    },
  ],
};
