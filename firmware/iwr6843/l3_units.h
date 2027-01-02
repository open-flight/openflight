/*
 * IWR6843: what one range bin and one frame are, in metres and seconds.
 *
 * The self-trigger's settings were tuned on one sweep: 60.0-63.8 GHz, which
 * gives 6 m over 128 bins, in frames 2 ms apart. Many of them are written in
 * bins and frames but mean a distance, a speed or a duration: how far short
 * of the ball the club is watched, how far a ball moves in a frame, how long
 * the club stays "near". A radio profile with a narrower sweep has wider
 * bins, and one with pauses has longer frames, so those settings have to
 * follow. This module holds the two scales and converts the settings once,
 * when the trigger is armed. The trackers keep working in bins and frames.
 *
 * Three kinds of setting, and only the first is converted:
 *   physical   a distance, a speed (bins per frame) or a duration
 *   tolerance  measurement scatter, in bins or points: it scales with the bin
 *              by itself. One written in metres follows the bin width.
 *   storage    array sizes and limits
 *
 * On the reference sweep every scale is exactly 1, so a setting comes out
 * bit for bit as it went in and recorded captures replay unchanged:
 *   - a range step within L3_UNITS_SNAP of 6 m / 128 is the reference step.
 *     The host and the board round the speed of light and the slope
 *     differently (0.07 %), which means nothing to a tracker.
 *   - a wavelength within L3_UNITS_SNAP of 4.84 mm is the reference.
 *   - frames up to L3_UNITS_FRAME_KEEP_US keep their counts. The shipped cfgs
 *     run 2 and 3 ms frames with the same counts, and every capture recorded
 *     so far is one of the two. A longer frame scales from 2 ms.
 *
 * Pure C: host-compiled for the tests and the replay.
 */
#ifndef L3_UNITS_H
#define L3_UNITS_H

#include <stdint.h>

#include "l3_ball_track.h"
#include "l3_club_track.h"
#include "l3_impact_fit.h"
#include "l3_leave.h"
#include "l3_scan.h"
#include "l3_trigger.h"

#define L3_UNITS_REF_BIN_M         (6.0F / 128.0F)
#define L3_UNITS_REF_WAVELENGTH_M  0.00484F
#define L3_UNITS_REF_FRAME_US      2000U
#define L3_UNITS_FRAME_KEEP_US     3000U
#define L3_UNITS_SNAP              0.005F
/* A line through fewer points has no scatter to judge it by. */
#define L3_UNITS_MIN_POINTS        3U

/* Of the leave stretch's reference bins (l3_scan.h leaveBins), this many are
 * one frame of a 90 m/s ball; the rest is distance beyond the band. */
#define L3_UNITS_LEAVE_STEP_BINS   4.0F

typedef struct {
    float    binWidthM;      /* one range bin */
    float    wavelengthM;    /* at the centre of the sampled sweep */
    uint32_t framePeriodUs;
    float    binScale;       /* bins here per reference bin */
    float    frameScale;     /* frames here per reference frame */
} l3_units_t;

/* The reference sweep: every scale 1. */
void l3_units_reference(l3_units_t *units);

/* The running sweep. A value of 0 keeps the reference for that quantity. */
void l3_units_set(l3_units_t *units, float binWidthM, float wavelengthM, uint32_t framePeriodUs);

/* 1 when two range steps are the same sweep (within L3_UNITS_SNAP). */
uint8_t l3_units_same_step(float binWidthM, float otherM);

/* A distance given in reference bins, in this sweep's bins. */
float l3_units_bins(const l3_units_t *units, float referenceBins);
/* The same for a whole number of bins: rounded, never 0. */
uint32_t l3_units_bin_count(const l3_units_t *units, uint32_t referenceBins);
/* A speed given in reference bins per reference frame. */
float l3_units_bins_per_frame(const l3_units_t *units, float referenceBinsPerFrame);
/* A duration given in reference frames: rounded, never 0. */
uint32_t l3_units_frames(const l3_units_t *units, uint32_t referenceFrames);
/* A track length given in points a reference frame apart: the fewest
 * points that span the same time, never under L3_UNITS_MIN_POINTS. Four
 * points at 2 ms span 6 ms; at 4 ms three points span 8. */
uint32_t l3_units_points(const l3_units_t *units, uint32_t referencePoints);
/* A tolerance sized in bins but written in metres: it follows the bin width. */
float l3_units_tolerance_m(const l3_units_t *units, float referenceM);
/* The Doppler readout is v = phase * wavelength / (4 pi T) with the reference
 * wavelength built in (l3_observation.h). Giving it this period in place of
 * the loop period T makes it read with this sweep's wavelength. */
float l3_units_doppler_period(const l3_units_t *units, float loopPeriodS);

/* Each module's settings for this sweep.
 * trig, scan, track and ball: call on a cfg fresh from its defaults.
 * leave and fit: may be called on a cfg already in use; only the fields
 * named here are set, from the module's defaults. */
void l3_units_trig(const l3_units_t *units, l3_trig_cfg_t *cfg);       /* approachBins, pastBins */
void l3_units_scan(const l3_units_t *units, l3_scan_cfg_t *cfg);       /* clubBins, leaveBins */
void l3_units_track(const l3_units_t *units, l3_track_cfg_t *cfg);     /* binWidthM, gate, steps */
void l3_units_ball(const l3_units_t *units, l3_ball_track_cfg_t *cfg); /* core, origin gate, metre gates */
void l3_units_leave(const l3_units_t *units, l3_leave_cfg_t *cfg);     /* binWidthM, startBins, club near/hold */
void l3_units_fit(const l3_units_t *units, l3_impact_fit_cfg_t *cfg);  /* binWidthM, bandSearchBins */

#endif /* L3_UNITS_H */
