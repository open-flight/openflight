/*
 * l3_fire.h - the self-trigger's fire record (#387, firmware 1.0.5).
 *
 * A .l3dump holds raw I/Q, not the state the self-trigger fired from: its
 * running floor built over seconds, the club track, the rule that fired, the
 * destination and band bins, and the settings in force. A replay that starts
 * cold cannot reproduce a false trigger. l3_fire_record_take copies that
 * state at the moment of fire; the dump carries the record (version 11) and
 * "triggerLog fire" prints it. Version 12 (firmware 1.0.6) appends where the
 * trigger aimed (l3_trig_dest_t) and when the Triggered notice was queued;
 * a version 11 dump holds the record up to maxStat and the points only.
 *
 * The record is packed with fixed widths: the dump writes it byte for byte
 * and the host (openflight.iwr6843.dump.FIRE_RECORD) reads the same layout.
 * Pure C: no TI headers, built on the host for tests.
 */
#ifndef L3_FIRE_H
#define L3_FIRE_H

#include <stdint.h>

#include "l3_band.h"
#include "l3_club_track.h"
#include "l3_impact.h"
#include "l3_leave.h"
#include "l3_trigger.h"

#define L3_FIRE_POINTS   L3_TRACK_POINTS  /* the club track's held points, oldest first */
#define L3_FIRE_MAX_BINS L3_TRIG_MAX_BINS /* the detector's per-bin max-hold */

/* Which rule fired: the club's range impact or the ball leaving the tee. */
#define L3_FIRE_SOURCE_NONE  0U
#define L3_FIRE_SOURCE_RANGE 1U
#define L3_FIRE_SOURCE_LEAVE 2U

typedef struct __attribute__((packed)) {
    uint32_t frame;              /* the frame the point was taken in */
    uint32_t timestampUs;
    float    rangeBin;
    float    radialVelocityMps;
    float    energy;
} l3_fire_point_t;

typedef struct __attribute__((packed)) {
    uint8_t  valid;              /* 0: no fire since the last rearm */
    uint8_t  source;             /* L3_FIRE_SOURCE_* */
    uint8_t  cause;              /* L3_IMPACT_CAUSE_* of the range impact */
    uint8_t  points;             /* club points held, <= L3_FIRE_POINTS */
    uint32_t frame;              /* pre frames captured when it fired */
    uint32_t impactTimestampUs;  /* the impact the fire predicted */
    uint16_t destBin;            /* the destination: the locked ball or the tee */
    uint16_t teeBin;             /* the configured tee bin */
    uint16_t approachBins;
    uint16_t pastBins;
    uint8_t  stat;               /* L3_TRIG_STAT_* */
    uint8_t  bandValid;
    uint8_t  trackWhy;           /* L3_TRACK_WHY_* of the club track */
    uint8_t  leaveFired;
    float    floor;              /* the running floor, in the statistic's units */
    float    threshold;          /* floor x snr in force */
    float    snr;
    uint32_t trigFrames;         /* frames the floor was built over */
    float    bandLoBin;
    float    bandHiBin;
    float    offsetS;            /* crossing time relative to the frame (+ ahead) */
    float    horizonS;           /* trackCfg impact settings in force */
    float    endM;
    float    endMinMps;
    float    leaveSpeedMps;
    float    leaveStartBin;
    uint16_t maxFirstBin;        /* region start that maxStat indexes from */
    uint16_t maxBins;
    float    maxStat[L3_FIRE_MAX_BINS];   /* the strongest statistic per bin since arming */
    l3_fire_point_t point[L3_FIRE_POINTS];
    /* v12 (#386): the aim and the notice. */
    uint8_t  destSource;         /* L3_TRIG_DEST_* */
    uint8_t  leadBins;           /* lockedBin - destBin when following a ball */
    uint16_t lockedBin;          /* the locked ball, L3_TRIG_NO_BIN without one */
    uint32_t noticeUs;           /* frame acquired -> Triggered queued, L3_FIRE_NO_TIME unknown */
} l3_fire_record_t;

#define L3_FIRE_NO_TIME 0xFFFFFFFFU

void l3_fire_record_clear(l3_fire_record_t *record);

/* Copy the state the trigger fired from. source is L3_FIRE_SOURCE_*. */
void l3_fire_record_take(l3_fire_record_t *record, uint8_t source, uint32_t frame,
                         uint32_t destBin, const l3_trig_t *trig,
                         const l3_club_track_t *track, const l3_impact_t *impact,
                         const l3_leave_t *leave, const l3_band_t *band);

/* Version 12: where the trigger aimed and how long after the frame was
 * acquired the Triggered notice was queued (L3_FIRE_NO_TIME: unknown). */
void l3_fire_record_set_aim(l3_fire_record_t *record, const l3_trig_dest_t *dest,
                            uint32_t noticeUs);

const char *l3_fire_source_name(uint8_t source);

/* sizeof(l3_fire_record_t): the host checks its parser against it. */
uint32_t l3_fire_record_size(void);

/* "fire valid=1 source=range cause=crossing frame=.. dest=.. ..." */
int32_t l3_fire_record_format(const l3_fire_record_t *record, char *out, uint32_t cap);

/* "fireaim dest=ball locked=43 lead=2 noticeus=310": 0 without a fire.
 * locked=- without a lock, noticeus=- when unknown. */
int32_t l3_fire_record_format_aim(const l3_fire_record_t *record, char *out, uint32_t cap);

/* "firept i=.. frame=.. t=.. bin=.. vr=.. energy=..": 0 past the last point. */
int32_t l3_fire_record_format_point(const l3_fire_record_t *record, uint32_t index, char *out,
                                    uint32_t cap);

#endif /* L3_FIRE_H */
