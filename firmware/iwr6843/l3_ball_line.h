/* IWR6843 ball search at RESULT: the ball's track from the outward line (#389)
 *
 * The live ball tracker has 2 ms a frame and follows what it sees first: on
 * the 2026-11 and 2026-12 captures its launch sat on something other than the
 * labelled ball on 26 of 119 launches, and 139 of 327 struck balls got no
 * launch at all. The outward search (l3_outward.h) runs after the result, on
 * the frozen ring, and looks for the one thing only a ball does: a line that
 * leaves the tee and keeps going. This module turns that line into the
 * ball's points.
 *
 * Per frame of the line, the strongest return within a bin of the line's
 * cell is its point (l3_ball_line_push). The points are then judged
 * (l3_ball_line_judge) on evidence the search did not use: their Doppler.
 * The search scored energy along a range x time line; each point's Doppler
 * is measured inside one frame. The points of one mover share one Doppler
 * (within coherentTolMps of their centre), and that Doppler is the line's
 * own range rate, up to the alias (within maxOffsetMps). A line through
 * noise, a walker's trail or the club's follow-through does not: the club's
 * labelled approach lines kept a quarter of their points coherent (median),
 * the 196 labelled balls all of them (median; 184 kept four in five).
 *
 * A judged line replaces the live launch (l3_ball_line_replaces) unless the
 * live launch already has its vertical angle and either moves at the line's
 * speed (the live track is the ball: nothing changes) or the line has fewer
 * than minPoints coherent points (a short line does not overrule a launch
 * the direction fit accepted). Replaying the 590 shared captures of
 * 2026-12-13, an adopted line lay on the hand-labelled ball on 35 of 35
 * labelled shots, the live launch on 93 of 119.
 *
 * Pure C, no hardware. The board fills it from the frozen ring in
 * "triggerLog outward" and rebuilds the ball track from it
 * (l3_ball_track_adopt_line).
 */
#ifndef L3_BALL_LINE_H
#define L3_BALL_LINE_H

#include <stdint.h>

#include "l3_launch.h"
#include "l3_observation.h"
#include "l3_outward.h"

/* One point a frame, and a track holds no more. */
#define L3_BALL_LINE_POINTS 32U
/* Bins either side of the line's cell handed to the extraction. */
#define L3_BALL_LINE_HALF 2U
/* A return whose peak is this close to the cell is the line's. */
#define L3_BALL_LINE_NEAR 1U
/* The extraction takes every local maximum: the search already chose. */
#define L3_BALL_LINE_FLOOR 1.0F
#define L3_BALL_LINE_SNR 1.0e-6F

enum {
    L3_BALL_LINE_WHY_NONE = 0,    /* not judged */
    L3_BALL_LINE_WHY_FEW,         /* under minPoints points */
    L3_BALL_LINE_WHY_INCOHERENT,  /* the points do not share a Doppler */
    L3_BALL_LINE_WHY_OFFSET,      /* their Doppler is not the line's range rate */
    L3_BALL_LINE_WHY_LIVE,        /* one mover, and the live launch stays */
    L3_BALL_LINE_WHY_ADOPT,       /* one mover: it replaces the live launch */
    L3_BALL_LINE_WHY_COUNT
};

typedef struct {
    uint32_t minPoints;          /* points a line needs; coherent ones, to overrule a
                                  * live launch that has its vertical angle */
    uint32_t minCoherent;        /* ... of which this many share the Doppler */
    float    minCoherentShare;   /* ... and this share of them */
    float    coherentTolMps;     /* a point's Doppler this close to the centre shares it */
    float    maxOffsetMps;       /* the centre against the line's range rate: a quarter
                                  * of the alias span keeps the alias beyond doubt */
    float    agreeMps;           /* a live launch with its vertical angle whose range
                                  * rate or speed is this close to the line's is kept */
} l3_ball_line_cfg_t;

typedef struct {
    uint32_t frame;
    uint32_t timestampUs;
    float    rangeBin;           /* global, sub-bin */
    float    dopplerAliasMps;
    float    dopplerPhaseRad;
    float    energy;
    float    coherence;
    float    confidence;
    uint8_t  peakBin;            /* global bin of the maximum */
    uint8_t  coherent;           /* judged: its Doppler is the mover's */
} l3_ball_line_point_t;

typedef struct {
    l3_ball_line_cfg_t cfg;
    uint32_t count;
    uint32_t coherent;           /* points sharing the central Doppler */
    float    rateMps;            /* least-squares range rate over the points */
    float    offsetMps;          /* the central Doppler less rateMps, wrapped */
    float    speedMps;           /* rateMps + offsetMps: along the line of sight */
    uint8_t  why;                /* L3_BALL_LINE_WHY_* */
    l3_ball_line_point_t points[L3_BALL_LINE_POINTS];
} l3_ball_line_t;

void l3_ball_line_cfg_defaults(l3_ball_line_cfg_t *cfg);
void l3_ball_line_reset(l3_ball_line_t *ballLine, const l3_ball_line_cfg_t *cfg);
/* The line's cell on a ring row (global bin); 0 before the line starts. */
uint32_t l3_ball_line_cell(const l3_outward_line_t *line, uint32_t row, uint32_t *cell);
/* The bins of a frame's window [windowFirst, windowFirst + windowCount) within
 * L3_BALL_LINE_HALF of cell, as a global first bin and a count; 0 when the
 * cell is outside the window. */
uint32_t l3_ball_line_span(uint32_t cell, uint32_t windowFirst, uint32_t windowCount,
                           uint32_t *first);
/* One frame: the observations of the span l3_ball_line_span gave. Returns 1
 * when the frame gave a point (a return peaking within L3_BALL_LINE_NEAR of
 * cell), 0 when it gave none or the line is full. params' snr is not used. */
uint32_t l3_ball_line_push(l3_ball_line_t *ballLine, const l3_obs_params_t *params,
                           uint32_t frame, uint32_t timestampUs, uint32_t cell,
                           uint32_t firstBin, const l3_bin_obs_t *obs, uint32_t count);
/* Judge the points pushed: 1 when they are one mover (why is then NONE until
 * l3_ball_line_replaces decides), 0 with why saying what failed. The range
 * rate is fitted through every point, then again through the ones sharing
 * the Doppler, and each point is flagged coherent or not: the ones that are
 * not (the club beside the tee on the line's first frames, mostly) stay out
 * of the track. velocitySpanMps is the Doppler's alias span. */
uint32_t l3_ball_line_judge(l3_ball_line_t *ballLine, float binWidthM, float velocitySpanMps);
/* Whether a judged line replaces the live launch; sets why to LIVE or ADOPT.
 * 0, why untouched, for a line that failed the judging. */
uint32_t l3_ball_line_replaces(l3_ball_line_t *ballLine, const l3_launch_t *live);
const char *l3_ball_line_why_name(uint8_t why);
/* "ball_line why=adopt points=14 coherent=13 speed=52.10 offset=-0.40": the
 * judged line, a line of its own in the outward reply; snprintf semantics. */
int32_t l3_ball_line_format(const l3_ball_line_t *ballLine, char *out, uint32_t cap);

#endif /* L3_BALL_LINE_H */
