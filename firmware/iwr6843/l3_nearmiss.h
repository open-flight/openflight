/* IWR6843 self-trigger near misses (#427): what a swing that did not fire
 * came closest to.
 *
 * When the self-trigger does not fire, nothing else is kept: no capture, no
 * fire record. Two balls of the 2026-12-04 range session were missed that
 * way, and since #426 the rules reject more on purpose (a club-in line of
 * three points, a ball's step that is not seen again). This module keeps,
 * for each swing that did not fire, how far each rule got:
 *
 *   - the range rules (l3_impact.h): the best the club-in line did, from a
 *     club track that gave no approach line at all (under three points, or
 *     moving away), through a line moving downrange that the fit refused and
 *     a usable line of too few points, to a crossing that never came within
 *     the horizon;
 *   - the ball-leave fallback (l3_leave.h): its candidate, a step outward at
 *     a ball's speed, and whether it was dropped or still waiting.
 *
 * A swing is the frames from the first that offers either until idleFrames
 * pass with neither; it is then recorded, newest first, and the last
 * L3_NEARMISS_KEEP are held. A fire drops the swing going on: it was not
 * missed. A swing that got no further than a club track without an approach
 * line is weak (noise and the backswing make them too): it takes the place
 * of a weak record before it, so they never fill more than every other slot.
 *
 * Time is counted in frames this module was shown (ticks): the board's own
 * frame count starts over at every arm. Pure C, no hardware.
 */
#ifndef L3_NEARMISS_H
#define L3_NEARMISS_H

#include <stdint.h>

#include "l3_impact.h"
#include "l3_impact_fit.h"
#include "l3_leave.h"

#define L3_NEARMISS_KEEP 3U /* recorded swings held, newest first */

/* How far the range rules got, in order: a later one is closer to a fire,
 * and passed and pending are as close as each other. The newest frame of
 * the closest kind is the one kept. */
enum {
    L3_NEARMISS_RANGE_NONE = 0,
    L3_NEARMISS_RANGE_NO_APPROACH, /* a club track of two points or more, no approach line */
    L3_NEARMISS_RANGE_NO_LINE,    /* three club points or more, downrange, the fit refused them */
    L3_NEARMISS_RANGE_FEW_POINTS, /* a usable club-in line of under impact minPoints points */
    L3_NEARMISS_RANGE_PASSED,     /* a line with enough points: the crossing already a horizon past */
    L3_NEARMISS_RANGE_PENDING,    /* ... or still beyond the horizon */
    L3_NEARMISS_RANGE_COUNT
};

/* How far the ball-leave fallback got. */
enum {
    L3_NEARMISS_LEAVE_NONE = 0,
    L3_NEARMISS_LEAVE_UNCONFIRMED, /* a step at a ball's speed, dropped: not seen again */
    L3_NEARMISS_LEAVE_CONFIRMING,  /* ... or still waiting when the swing ended */
    L3_NEARMISS_LEAVE_COUNT
};

/* Which rule a record is filed under: the one that got further. */
enum {
    L3_NEARMISS_RULE_NONE = 0,
    L3_NEARMISS_RULE_RANGE,
    L3_NEARMISS_RULE_LEAVE,
    L3_NEARMISS_RULE_COUNT
};

typedef struct {
    uint32_t idleFrames; /* frames with nothing offered that end a swing */
} l3_nearmiss_cfg_t;

typedef struct {
    uint32_t tick;       /* the last frame the record took (either rule this close), in ticks */
    uint8_t  rangeWhy;   /* L3_NEARMISS_RANGE_* */
    uint8_t  fitWhy;     /* the club-in line's L3_FIT_WHY_* on that frame */
    uint8_t  clubPoints; /* the points that line was fitted to; the track's, without a line */
    uint8_t  leaveWhy;   /* L3_NEARMISS_LEAVE_* */
    uint8_t  ballPoints; /* the candidate's points */
    uint8_t  ballHits;   /* frames that carried it on, of cfg.confirmHits needed */
    float    clubBin;    /* the club track's newest point then */
    float    clubSnr;    /* ... its return over the trigger's floor */
    float    clubNeed;   /* ... against the trigger's snr */
    float    clubMps;    /* the club-in line's speed: the approach */
    float    offsetS;    /* the crossing relative to that frame (+ ahead); 0 without one */
    float    ballBin;    /* the candidate's newest point */
    float    ballSnr;    /* ... its return over the stretch's median */
    float    ballNeed;   /* ... against confirmSnr */
    float    ballMps;    /* the candidate's speed */
} l3_nearmiss_rec_t;

typedef struct {
    l3_nearmiss_cfg_t cfg;
    uint8_t   open;      /* cur holds the swing going on */
    uint8_t   clubRun;   /* the club track's points, set by a point this frame; else 0 */
    uint32_t  ticks;     /* frames shown since init */
    uint32_t  lastTick;  /* the last frame that offered anything */
    uint32_t  count;     /* swings recorded since init */
    uint32_t  kept;      /* records held in rec[], newest first */
    float     clubBin;   /* the club track's newest point (l3_nearmiss_club_point) */
    float     clubSnr;
    l3_nearmiss_rec_t cur;
    l3_nearmiss_rec_t rec[L3_NEARMISS_KEEP];
} l3_nearmiss_t;

void l3_nearmiss_cfg_defaults(l3_nearmiss_cfg_t *cfg);
void l3_nearmiss_init(l3_nearmiss_t *nm, const l3_nearmiss_cfg_t *cfg);
const char *l3_nearmiss_range_name(uint8_t why);
const char *l3_nearmiss_leave_name(uint8_t why);
const char *l3_nearmiss_rule_name(uint8_t rule);
/* The rule a record is filed under: the fallback's when it had a candidate
 * and the club-in line never had enough points, else the range rules'. */
uint8_t l3_nearmiss_rule(const l3_nearmiss_rec_t *rec);
/* The club track took a point this frame: its bin, its return over the
 * floor, and the points the track now holds. Call before this frame's
 * l3_nearmiss_observe. */
void l3_nearmiss_club_point(l3_nearmiss_t *nm, float rangeBin, float snr, uint32_t points);
/* One armed frame on which nothing fired, after the rules ran. clubIn is this
 * frame's club-in estimate and impact the range impact it was offered to;
 * needSnr the trigger's snr. A NULL clubIn or leave offers nothing for that
 * rule. */
void l3_nearmiss_observe(l3_nearmiss_t *nm, const l3_fit_estimate_t *clubIn,
                         const l3_impact_t *impact, const l3_leave_t *leave, float needSnr);
/* The self-trigger fired: the swing going on was not missed. */
void l3_nearmiss_fired(l3_nearmiss_t *nm);
/* Records to print: the swing going on (if any) first, then the recorded
 * ones, newest first. */
uint32_t l3_nearmiss_records(const l3_nearmiss_t *nm);
/* Record index of l3_nearmiss_records, or NULL past the end. */
const l3_nearmiss_rec_t *l3_nearmiss_record(const l3_nearmiss_t *nm, uint32_t index);
/* "nearmiss n=2 held=3" */
int32_t l3_nearmiss_format(const l3_nearmiss_t *nm, char *out, uint32_t cap);
/* Three short lines a record (the CLI writes at most 255 characters a line);
 * each returns 0 past the end.
 * "nearmiss i=0 open=1 agems=46 rule=leave": agems is the armed time since
 * the record's last frame, at framePeriodUs a frame. */
int32_t l3_nearmiss_format_record(const l3_nearmiss_t *nm, uint32_t index, uint32_t framePeriodUs,
                                  char *out, uint32_t cap);
/* "nearrange i=0 why=few_points fit=ok points=3 bin=39.67 snr=5.20 need=2.00
 *  mps=31.20 offsetms=4.10" */
int32_t l3_nearmiss_format_range(const l3_nearmiss_t *nm, uint32_t index, char *out,
                                 uint32_t cap);
/* "nearleave i=0 why=unconfirmed points=2 hits=0 bin=43.70 snr=7.70 need=4.00
 *  mps=25.10" */
int32_t l3_nearmiss_format_leave(const l3_nearmiss_t *nm, uint32_t index, char *out,
                                 uint32_t cap);

#endif /* L3_NEARMISS_H */
