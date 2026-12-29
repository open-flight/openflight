/* IWR6843 ball-leave fallback: fire the self-trigger on the ball leaving.
 *
 * The club rules (l3_impact.h) fire from the club's approach. When the club
 * is not seen before launch (the early 2026-08-09 captures lose it 3-5 frames
 * out), nothing fires. Before impact the tee band hides the ball, so the first
 * return to stand beyond the band's far edge, starting within startBins of it
 * and stepping outward on the next frame at a ball's speed, is the ball: on
 * every labelled swing the ball goes first and the club follows 1-10 frames
 * later, slower (0.3-1.7 bins a frame against the ball's 1.5-3.6). Impact is
 * dated by running its line back to the ball's rest bin.
 *
 * The step alone is not the ball (#426). On the sound-frozen swings it fired
 * 42 of 71, 6-15 ms after the ball first showed; live on firmware 1.0.5 and
 * 1.0.6 the same step fired 43 triggers that were wrong or rejected, 23-69 ms
 * early and in the backswing. What separates them is whether the return keeps going: so the
 * step only starts a candidate, and the rule fires once confirmHits of the
 * next confirmFrames frames hold a return that carries it on. Each such
 * return joins the candidate, and its points seed the ball tracker
 * (l3_ball_track_seed). A candidate that cannot reach confirmHits any more is
 * dropped and the rule starts over. confirmFrames 0 fires on the step, as
 * before.
 *
 * A return carries the candidate on when it is further out than its newest
 * point, by at least L3_LEAVE_MIN_ADVANCE of what its line says and by no
 * more than a ball at maxSpeedMps, and lies beside the line. Two things were
 * measured on the labelled swings and shape that:
 *  - The line from the start runs slow. The start is the ball at rest for
 *    part of its frame, or its ridge showing past the band's edge (the ball
 *    labelled at 49.4 gave a start at 51.1), so start to step read 1.9 bins a
 *    frame where the ball then flew 3.4. Until a confirming return has
 *    joined, a return may be any distance ahead of the line and at most
 *    confirmBins behind it; after that the line runs from the step, between
 *    flight points only, and a return is within confirmBins of it either way.
 *  - The ball fades as it goes. Two to four frames out it stood at 3.7-7.3
 *    times the median beyond the band, where the rule's own snr asks 6. So
 *    while a candidate waits its returns are read at confirmSnr: a weaker
 *    return beside a line is still worth more than a strong one anywhere.
 *
 * While a candidate waits the stretch the rule reads follows it
 * (l3_leave_expected, l3_scan_leave_follow): a driver's ball is past the
 * leaveBins beyond the band on its second frame. Nothing new can start
 * until the candidate is confirmed or dropped.
 *
 * The returns it watches are its own (l3_leave_targets). The trigger's floor
 * is learned where the club swings through, and the leaving ball stands at
 * only 0.4-1.2 times it; against the median of the bins beyond the band it
 * stands at 4-18 times (5th percentile 6.9). Standing clutter out there can
 * be as strong, which is why it takes a step outward at a ball's speed, and
 * noise over a quiet stretch's median can hop between bins as fast. So it is
 * armed only for clubHoldFrames after the club was near the ball
 * (l3_leave_club_near): the ball leaves once the club reaches it, 5-8 frames
 * after the club was last seen on the rescued swings, 4-7.4 bins short of the
 * band. Armed on the approach alone, a ridge left beyond a band still centred
 * on a wrong tee fired mid-downswing; so too a start from nothing must be a
 * return with nothing within newBins of it on the frame before, where the
 * ridge always has itself.
 *
 * The confirmation can be changed on a running board ("trackCfg leave",
 * l3_leave_cfg_confirm), so a rig it loses shots on can go back to the step
 * alone without another image (#491). Pure C, no hardware.
 */
#ifndef L3_LEAVE_H
#define L3_LEAVE_H

#include <stdint.h>

#include "l3_observation.h"

/* Bins beyond the edge needed to take their median. */
#define L3_LEAVE_MIN_FLOOR_BINS 6U
/* The club track counts as approaching when active with this many points:
 * one association, so it has moved. */
#define L3_LEAVE_CLUB_MIN_POINTS 2U
/* The ball's points the rule keeps: the start, the step and the confirming
 * returns (so confirmHits is at most two). */
#define L3_LEAVE_POINTS 4U
#define L3_LEAVE_MAX_CONFIRM_FRAMES 8U
/* A confirming return went on by at least this share of what the candidate's
 * line says: a return that stays where the last one was is not the ball,
 * however close a slow line keeps to it. */
#define L3_LEAVE_MIN_ADVANCE 0.5F
/* What l3_leave_cfg_confirm takes for confirmBins and confirmSnr. */
#define L3_LEAVE_CONFIRM_BINS_MIN 0.25F
#define L3_LEAVE_CONFIRM_BINS_MAX 8.0F
#define L3_LEAVE_CONFIRM_SNR_MIN 1.0F
#define L3_LEAVE_CONFIRM_SNR_MAX 100.0F
#define L3_LEAVE_CONFIRM_VALUES 4U

typedef struct {
    float startBins;      /* the first return lies within this beyond the band's edge */
    float minSpeedMps;    /* the step outward is a ball's: at least this */
    float maxSpeedMps;    /* and at most this */
    float binWidthM;      /* range bin width */
    float snr;            /* a return stands this far over the median beyond the edge */
    uint32_t clubHoldFrames; /* armed this many frames after the club was near the ball */
    float clubNearBins;   /* near: the club's newest point within this of the band's near edge */
    float newBins;        /* a start from nothing had no return within this last frame */
    uint32_t confirmFrames; /* frames after the step to see the ball go on; 0 fires on the step */
    uint32_t confirmHits;   /* of those, frames that must hold a return that carries it on */
    float confirmBins;    /* beside its line: within this of it */
    float confirmSnr;     /* while a candidate waits, a return stands this far over the median */
} l3_leave_cfg_t;

enum {
    L3_LEAVE_WHY_NONE = 0,
    L3_LEAVE_WHY_NOCLUB,    /* the club not near the ball within clubHoldFrames */
    L3_LEAVE_WHY_IDLE,      /* nothing beyond the band's edge */
    L3_LEAVE_WHY_FAR,       /* the nearest return beyond it starts too far out */
    L3_LEAVE_WHY_STOOD,     /* it stood within newBins last frame: a ridge, not a ball */
    L3_LEAVE_WHY_STARTED,   /* a return just beyond the edge: the ball, if it moves */
    L3_LEAVE_WHY_SLOW,      /* nothing stepped out at a ball's speed: restarted */
    L3_LEAVE_WHY_FIRED,
    L3_LEAVE_WHY_CONFIRMING,  /* it stepped out at a ball's speed: seen again, it is the ball */
    L3_LEAVE_WHY_UNCONFIRMED, /* it did not go on along its line: dropped, started over */
    L3_LEAVE_WHY_COUNT
};

typedef struct {
    l3_leave_cfg_t cfg;
    uint8_t   fired;
    uint8_t   why;                /* last update */
    uint8_t   started;            /* startBin/startUs hold the first return */
    uint8_t   confirming;         /* a candidate (start and step) waits to be seen again */
    uint8_t   confirmLooked;      /* frames looked at since the step */
    uint8_t   confirmHit;         /* of those, frames with a return that carried it on */
    uint32_t  clubHold;           /* frames the rule stays armed, counting down */
    uint32_t  prevCount;          /* the last frame's returns, for a new start */
    float     prevBins[L3_OBS_MAX_TARGETS];
    float     startBin;
    uint32_t  startUs;
    float     speedMps;           /* the line's speed: start to step, then step to newest */
    uint32_t  impactTimestampUs;  /* the line run back to the rest bin, when fired */
    uint32_t  points;             /* the ball's points held in point[], oldest first */
    l3_target_obs_t point[L3_LEAVE_POINTS]; /* to seed the ball tracker */
    uint32_t  counters[L3_LEAVE_WHY_COUNT];
} l3_leave_t;

void l3_leave_cfg_defaults(l3_leave_cfg_t *cfg);
/* Set the confirmation from count values in the order confirmFrames
 * (0..L3_LEAVE_MAX_CONFIRM_FRAMES; 0 fires on the step), confirmHits (0..2,
 * no more than confirmFrames; 0 fires on the step too), confirmBins, confirmSnr
 * (the bounds above). Those left out take l3_leave_cfg_defaults' values,
 * confirmHits no more than confirmFrames; count 0 is the defaults. The rest
 * of cfg is kept. Returns 0, or -1 with cfg untouched when count is over
 * L3_LEAVE_CONFIRM_VALUES or a value is out of bounds or not whole where it
 * counts frames. */
int32_t l3_leave_cfg_confirm(l3_leave_cfg_t *cfg, uint32_t count, const float *values);
void l3_leave_init(l3_leave_t *leave, const l3_leave_cfg_t *cfg);
/* Forget a fire and a start so the rule can fire again; counters survive. */
void l3_leave_rearm(l3_leave_t *leave);
const char *l3_leave_why_name(uint8_t why);
/* 1 when the club track (active, count points, newest at newestBin) is an
 * approach within cfg->clubNearBins of the band's near edge loBin, or past it. */
uint8_t l3_leave_club_near(const l3_leave_cfg_t *cfg, uint8_t active, uint32_t count,
                           float newestBin, float loBin);
/* The returns the rule watches, from one pre-impact frame's whole-window
 * observations (global first bin firstBin, count bins): targets beyond
 * edgeBin whose statistic (params->stat) is at least cfg.snr times the
 * median statistic of the bins beyond it (cfg.confirmSnr while a candidate
 * waits to be seen again). Fewer than L3_LEAVE_MIN_FLOOR_BINS
 * bins beyond the edge give none. Returns how many were written to out;
 * *floor (when not NULL) receives the median, the noise of the stretch the
 * ball flies into, which the ball tracker's 16-bin post window freezes as its
 * floor (l3_scan.h); left untouched when there were too few bins. */
uint32_t l3_leave_targets(const l3_leave_t *leave, const l3_obs_params_t *params,
                          const l3_bin_obs_t *obs, uint32_t firstBin, uint32_t count,
                          uint32_t frame, uint32_t timestampUs, float edgeBin,
                          l3_target_obs_t *out, uint32_t maxOut, float *floor);
/* One pre-impact frame's l3_leave_targets: edgeBin is the band's far edge,
 * originBin the ball's rest bin, clubNear l3_leave_club_near for this frame.
 * Returns 1 on the update that fires; later updates are ignored until
 * l3_leave_rearm. */
int32_t l3_leave_update(l3_leave_t *leave, const l3_target_obs_t *targets, uint32_t n,
                        float edgeBin, float originBin, uint8_t clubNear);
/* 1 while a candidate waits to be seen again, with *bin where its line is at
 * nowUs: the stretch to read on that frame is around it. 0 otherwise (*bin
 * untouched). */
uint8_t l3_leave_expected(const l3_leave_t *leave, uint32_t nowUs, float *bin);
/* How many of point[] start the ball's flight on the frame the trigger fires
 * (l3_ball_track_seed): the fired rule's points, or a waiting candidate's
 * when a club rule fired first. The club arriving agrees with a return that
 * stepped out at a ball's speed, and the club rule's fire ends the frames the
 * candidate would have been seen again on: three labelled swings lost their
 * ball that way. 0 when there is nothing to start from. */
uint32_t l3_leave_seed_points(const l3_leave_t *leave);
/* "leave fired=1 why=fired start=47.00 speed=43.75 t=25714 fired_n=1 points=4
 *  unconfirmed_n=0 confirmFrames=3 confirmHits=2 confirmBins=1.50
 *  confirmSnr=4.00": the last four are the confirmation in force. */
int32_t l3_leave_format(const l3_leave_t *leave, char *out, uint32_t cap);

#endif /* L3_LEAVE_H */
