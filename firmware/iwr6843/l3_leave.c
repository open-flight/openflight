/* See l3_leave.h. */
#include <stdio.h>
#include <string.h>

#include "l3_impact_fit.h"
#include "l3_leave.h"
#include "l3_text.h"

static const char *const kWhyNames[L3_LEAVE_WHY_COUNT] = {
    "none", "noclub", "idle", "far", "stood", "started", "slow", "fired", "confirming",
    "unconfirmed"
};

void l3_leave_cfg_defaults(l3_leave_cfg_t *cfg)
{
    memset(cfg, 0, sizeof(*cfg));
    cfg->startBins = 4.0F;       /* the ball clears the band's edge by 1-3 bins a frame */
    cfg->minSpeedMps = 22.0F;    /* a return jittering beyond the band walked out at 20.3 */
    cfg->maxSpeedMps = 90.0F;    /* well past any ball: a jump, not a flight */
    cfg->binWidthM = 6.0F / 128.0F;
    cfg->snr = 6.0F;             /* 4-6 fire the same labelled swings: the most margin */
    cfg->clubHoldFrames = 10U;   /* the ball left 5-8 frames after the club was last seen */
    cfg->clubNearBins = 10.0F;   /* last seen 4-7.4 bins short of the band */
    cfg->newBins = 1.0F;         /* a standing ridge jitters about a bin a frame */
    cfg->confirmFrames = 3U;     /* 4-6 ms more at 2 ms frames: the range rules still go first */
    cfg->confirmHits = 2U;
    cfg->confirmBins = 1.5F;
    cfg->confirmSnr = 4.0F;      /* the ball two to four frames out stood at 3.7-7.3 */
}

/* 1 when value is a whole number within lo..hi. NaN is neither. */
static uint8_t l3_leave_whole_within(float value, uint32_t lo, uint32_t hi)
{
    if (!(value >= (float)lo && value <= (float)hi)) {
        return 0U;
    }
    return (value == (float)(uint32_t)value) ? 1U : 0U;
}

int32_t l3_leave_cfg_confirm(l3_leave_cfg_t *cfg, uint32_t count, const float *values)
{
    l3_leave_cfg_t defaults;
    uint32_t frames;
    uint32_t hits;
    float bins;
    float snr;

    l3_leave_cfg_defaults(&defaults);
    frames = defaults.confirmFrames;
    hits = defaults.confirmHits;
    bins = defaults.confirmBins;
    snr = defaults.confirmSnr;
    if (count > L3_LEAVE_CONFIRM_VALUES) {
        return -1;
    }
    if (count >= 1U) {
        if (!l3_leave_whole_within(values[0], 0U, L3_LEAVE_MAX_CONFIRM_FRAMES)) {
            return -1;
        }
        frames = (uint32_t)values[0];
        if (hits > frames) {
            hits = frames;
        }
    }
    if (count >= 2U) {
        if (!l3_leave_whole_within(values[1], 0U, L3_LEAVE_POINTS - 2U) ||
            (uint32_t)values[1] > frames) {
            return -1;
        }
        hits = (uint32_t)values[1];
    }
    if (count >= 3U) {
        if (!(values[2] >= L3_LEAVE_CONFIRM_BINS_MIN &&
              values[2] <= L3_LEAVE_CONFIRM_BINS_MAX)) {
            return -1;
        }
        bins = values[2];
    }
    if (count >= 4U) {
        if (!(values[3] >= L3_LEAVE_CONFIRM_SNR_MIN &&
              values[3] <= L3_LEAVE_CONFIRM_SNR_MAX)) {
            return -1;
        }
        snr = values[3];
    }
    cfg->confirmFrames = frames;
    cfg->confirmHits = hits;
    cfg->confirmBins = bins;
    cfg->confirmSnr = snr;
    return 0;
}

uint8_t l3_leave_club_near(const l3_leave_cfg_t *cfg, uint8_t active, uint32_t count,
                           float newestBin, float loBin)
{
    return (active && count >= L3_LEAVE_CLUB_MIN_POINTS &&
            loBin - newestBin <= cfg->clubNearBins) ? 1U : 0U;
}

void l3_leave_init(l3_leave_t *leave, const l3_leave_cfg_t *cfg)
{
    memset(leave, 0, sizeof(*leave));
    leave->cfg = *cfg;
    /* What the state can hold: a look per frame, a point per hit. */
    if (leave->cfg.confirmFrames > L3_LEAVE_MAX_CONFIRM_FRAMES) {
        leave->cfg.confirmFrames = L3_LEAVE_MAX_CONFIRM_FRAMES;
    }
    if (leave->cfg.confirmHits > L3_LEAVE_POINTS - 2U) {
        leave->cfg.confirmHits = L3_LEAVE_POINTS - 2U;
    }
    if (leave->cfg.confirmHits > leave->cfg.confirmFrames) {
        leave->cfg.confirmHits = leave->cfg.confirmFrames;
    }
}

/* Drop a start or a candidate: the next return starts over. */
static void l3_leave_forget(l3_leave_t *leave)
{
    leave->started = 0U;
    leave->confirming = 0U;
    leave->confirmLooked = 0U;
    leave->confirmHit = 0U;
    leave->points = 0U;
}

void l3_leave_rearm(l3_leave_t *leave)
{
    leave->fired = 0U;
    leave->why = L3_LEAVE_WHY_NONE;
    l3_leave_forget(leave);
    leave->clubHold = 0U;
    leave->prevCount = 0U;
    leave->startBin = 0.0F;
    leave->startUs = 0U;
    leave->speedMps = 0.0F;
    leave->impactTimestampUs = 0U;
}

static int32_t l3_leave_note(l3_leave_t *leave, uint8_t why)
{
    leave->why = why;
    leave->counters[why]++;
    return (why == L3_LEAVE_WHY_FIRED) ? 1 : 0;
}

uint32_t l3_leave_targets(const l3_leave_t *leave, const l3_obs_params_t *params,
                          const l3_bin_obs_t *obs, uint32_t firstBin, uint32_t count,
                          uint32_t frame, uint32_t timestampUs, float edgeBin,
                          l3_target_obs_t *out, uint32_t maxOut, float *floor)
{
    l3_obs_params_t own = *params;
    uint32_t skip;
    uint32_t beyond;
    float median;

    /* The first local bin strictly beyond the edge. */
    skip = (edgeBin < (float)firstBin) ? 0U : (uint32_t)edgeBin + 1U - firstBin;
    if (skip >= count || count - skip < L3_LEAVE_MIN_FLOOR_BINS) {
        return 0U;
    }
    beyond = count - skip;
    if (beyond > L3_OBS_MAX_BINS) {
        beyond = L3_OBS_MAX_BINS;
    }
    median = l3_obs_median(own.stat, &obs[skip], beyond);
    if (floor != NULL) {
        *floor = median;
    }
    /* Beside a candidate's line a weaker return is still the ball. */
    own.snr = leave->confirming ? leave->cfg.confirmSnr : leave->cfg.snr;
    return l3_obs_extract(&own, frame, timestampUs, firstBin + skip, &obs[skip], beyond, median,
                          out, maxOut);
}

/* The nearest return strictly beyond the edge, or -1. */
static int32_t l3_leave_nearest(const l3_target_obs_t *targets, uint32_t n, float edgeBin)
{
    int32_t best = -1;
    uint32_t i;

    for (i = 0U; i < n; i++) {
        if (targets[i].rangeBin > edgeBin &&
            (best < 0 || targets[i].rangeBin < targets[best].rangeBin)) {
            best = (int32_t)i;
        }
    }
    return best;
}

/* 1 when a return stood within newBins of bin on the frame before. */
static uint8_t l3_leave_stood(const l3_leave_t *leave, float bin)
{
    uint32_t i;

    for (i = 0U; i < leave->prevCount; i++) {
        float gap = bin - leave->prevBins[i];

        if (gap <= leave->cfg.newBins && gap >= -leave->cfg.newBins) {
            return 1U;
        }
    }
    return 0U;
}

/* Start from the nearest return beyond the edge when it is close to it.
 * Returns the verdict: started or far. */
static uint8_t l3_leave_start(l3_leave_t *leave, const l3_target_obs_t *nearest, float edgeBin)
{
    l3_leave_forget(leave);
    if (nearest->rangeBin - edgeBin > leave->cfg.startBins) {
        return L3_LEAVE_WHY_FAR;
    }
    leave->started = 1U;
    leave->startBin = nearest->rangeBin;
    leave->startUs = nearest->timestampUs;
    leave->point[0] = *nearest;
    leave->points = 1U;
    return L3_LEAVE_WHY_STARTED;
}

/* The speed of the line from the start to target, or 0 when it is not
 * further out and later than the start. */
static float l3_leave_speed(const l3_leave_t *leave, const l3_target_obs_t *target)
{
    /* Wrap-safe: the difference of two timestamps. */
    float dtS = (float)(int32_t)(target->timestampUs - leave->startUs) * 1.0e-6F;
    float stepBins = target->rangeBin - leave->startBin;

    if (dtS <= 0.0F || stepBins <= 0.0F) {
        return 0.0F;
    }
    return stepBins * leave->cfg.binWidthM / dtS;
}

static uint8_t l3_leave_ball_speed(const l3_leave_t *leave, float speed)
{
    return (speed >= leave->cfg.minSpeedMps && speed <= leave->cfg.maxSpeedMps) ? 1U : 0U;
}

/* The point the candidate's line runs from: the start while it has only the
 * start and the step, the step once a confirming return has joined. The
 * start is the ball still at rest for part of its frame, or its ridge
 * showing past the band's edge, so a line from it runs slow. */
static const l3_target_obs_t *l3_leave_anchor(const l3_leave_t *leave)
{
    return &leave->point[(leave->points >= 3U) ? 1U : 0U];
}

/* A point joins the candidate: its line now runs from the anchor to it. */
static void l3_leave_extend(l3_leave_t *leave, const l3_target_obs_t *target)
{
    const l3_target_obs_t *anchor;

    if (leave->points < L3_LEAVE_POINTS) {
        leave->point[leave->points++] = *target;
    }
    anchor = l3_leave_anchor(leave);
    /* Wrap-safe: the difference of two timestamps. Each point is later and
     * further out than the one before, so the speed is over zero. */
    leave->speedMps = (target->rangeBin - anchor->rangeBin) * leave->cfg.binWidthM /
                      ((float)(int32_t)(target->timestampUs - anchor->timestampUs) * 1.0e-6F);
}

/* The ball: run its line back to the rest bin. */
static uint8_t l3_leave_fire(l3_leave_t *leave, float originBin)
{
    const l3_target_obs_t *anchor = l3_leave_anchor(leave);
    float backS = (anchor->rangeBin - originBin) * leave->cfg.binWidthM / leave->speedMps;

    leave->fired = 1U;
    leave->confirming = 0U;
    leave->impactTimestampUs = anchor->timestampUs - l3_round_us(backS * 1.0e6F);
    return L3_LEAVE_WHY_FIRED;
}

/* How far target lies off the candidate's line when it carries the ball on,
 * or a negative value when it does not. It carries it on when it is further
 * out than the newest point by at least L3_LEAVE_MIN_ADVANCE of what the line
 * says, by no more than a ball at maxSpeedMps, and no further behind the line
 * than confirmBins; once the line runs between flight points, no further
 * ahead of it either (before that the line runs slow, and the ball is ahead
 * of it). */
static float l3_leave_carries_on(const l3_leave_t *leave, const l3_target_obs_t *target)
{
    const l3_target_obs_t *newest = &leave->point[leave->points - 1U];
    /* Wrap-safe: the difference of two timestamps. */
    float dtS = (float)(int32_t)(target->timestampUs - newest->timestampUs) * 1.0e-6F;
    float advance = target->rangeBin - newest->rangeBin;
    float lineBins;
    float expected;
    float gap;

    if (dtS <= 0.0F || advance <= 0.0F) {
        return -1.0F;
    }
    lineBins = leave->speedMps * dtS / leave->cfg.binWidthM;
    if (advance < L3_LEAVE_MIN_ADVANCE * lineBins ||
        advance * leave->cfg.binWidthM / dtS > leave->cfg.maxSpeedMps ||
        !l3_leave_expected(leave, target->timestampUs, &expected)) {
        return -1.0F;
    }
    gap = target->rangeBin - expected;
    if (gap < -leave->cfg.confirmBins || (leave->points >= 3U && gap > leave->cfg.confirmBins)) {
        return -1.0F;
    }
    return (gap < 0.0F) ? -gap : gap;
}

/* One frame of a candidate waiting to be seen again: the return nearest its
 * line among those that carry it on joins it. */
static uint8_t l3_leave_confirm(l3_leave_t *leave, const l3_target_obs_t *targets, uint32_t n,
                                float originBin)
{
    float bestGap = 0.0F;
    int32_t best = -1;
    uint32_t i;

    for (i = 0U; i < n; i++) {
        float gap = l3_leave_carries_on(leave, &targets[i]);

        if (gap >= 0.0F && (best < 0 || gap < bestGap)) {
            best = (int32_t)i;
            bestGap = gap;
        }
    }
    leave->confirmLooked++;
    if (best >= 0) {
        leave->confirmHit++;
        l3_leave_extend(leave, &targets[best]);
    }
    if (leave->confirmHit >= leave->cfg.confirmHits) {
        return l3_leave_fire(leave, originBin);
    }
    if ((uint32_t)(leave->confirmLooked - leave->confirmHit) >
        leave->cfg.confirmFrames - leave->cfg.confirmHits) {
        /* Too many frames without it: not a ball. */
        l3_leave_forget(leave);
        return L3_LEAVE_WHY_UNCONFIRMED;
    }
    return L3_LEAVE_WHY_CONFIRMING;
}

/* This frame's verdict; fires by setting leave->fired. */
static uint8_t l3_leave_step(l3_leave_t *leave, const l3_target_obs_t *targets, uint32_t n,
                             float edgeBin, float originBin, uint8_t clubNear)
{
    int32_t nearest;
    uint32_t i;

    /* Armed only once the club has reached the ball. */
    if (clubNear) {
        leave->clubHold = leave->cfg.clubHoldFrames;
    } else if (leave->clubHold > 0U) {
        leave->clubHold--;
    }
    if (leave->confirming) {
        /* A candidate is seen through, armed or not: it began armed. */
        return l3_leave_confirm(leave, targets, n, originBin);
    }
    if (leave->clubHold == 0U) {
        l3_leave_forget(leave);
        return L3_LEAVE_WHY_NOCLUB;
    }
    nearest = l3_leave_nearest(targets, n, edgeBin);
    if (nearest < 0) {
        l3_leave_forget(leave);
        return L3_LEAVE_WHY_IDLE;
    }
    if (leave->started) {
        for (i = 0U; i < n; i++) {
            float speed = l3_leave_speed(leave, &targets[i]);

            if (l3_leave_ball_speed(leave, speed)) {
                /* A step out at a ball's speed. */
                l3_leave_extend(leave, &targets[i]);
                if (leave->cfg.confirmHits == 0U) {
                    return l3_leave_fire(leave, originBin);
                }
                leave->confirming = 1U;
                leave->confirmLooked = 0U;
                leave->confirmHit = 0U;
                return L3_LEAVE_WHY_CONFIRMING;
            }
        }
        /* Nothing moved out at a ball's speed: the newest return continues it. */
        (void)l3_leave_start(leave, &targets[nearest], edgeBin);
        return L3_LEAVE_WHY_SLOW;
    }
    /* From nothing, only something new: not a return that stood there. */
    if (l3_leave_stood(leave, targets[nearest].rangeBin)) {
        return L3_LEAVE_WHY_STOOD;
    }
    return l3_leave_start(leave, &targets[nearest], edgeBin);
}

int32_t l3_leave_update(l3_leave_t *leave, const l3_target_obs_t *targets, uint32_t n,
                        float edgeBin, float originBin, uint8_t clubNear)
{
    uint8_t why;
    uint32_t i;

    if (leave->fired) {
        return 0;
    }
    why = l3_leave_step(leave, targets, n, edgeBin, originBin, clubNear);
    /* Remembered armed or not: the next start is judged against it. */
    leave->prevCount = (n < L3_OBS_MAX_TARGETS) ? n : L3_OBS_MAX_TARGETS;
    for (i = 0U; i < leave->prevCount; i++) {
        leave->prevBins[i] = targets[i].rangeBin;
    }
    return l3_leave_note(leave, why);
}

uint8_t l3_leave_expected(const l3_leave_t *leave, uint32_t nowUs, float *bin)
{
    const l3_target_obs_t *anchor;

    if (!leave->confirming || leave->fired) {
        return 0U;
    }
    anchor = l3_leave_anchor(leave);
    /* Wrap-safe: the difference of two timestamps. */
    *bin = anchor->rangeBin + leave->speedMps *
                                  (float)(int32_t)(nowUs - anchor->timestampUs) * 1.0e-6F /
                                  leave->cfg.binWidthM;
    return 1U;
}

uint32_t l3_leave_seed_points(const l3_leave_t *leave)
{
    return ((leave->fired || leave->confirming) && leave->points >= 2U) ? leave->points : 0U;
}

const char *l3_leave_why_name(uint8_t why)
{
    return (why < L3_LEAVE_WHY_COUNT) ? kWhyNames[why] : "?";
}

int32_t l3_leave_format(const l3_leave_t *leave, char *out, uint32_t cap)
{
    char startText[16];
    char speedText[16];
    char binsText[16];
    char snrText[16];

    l3_text_fixed2(leave->startBin, startText, sizeof(startText));
    l3_text_fixed2(leave->speedMps, speedText, sizeof(speedText));
    l3_text_fixed2(leave->cfg.confirmBins, binsText, sizeof(binsText));
    l3_text_fixed2(leave->cfg.confirmSnr, snrText, sizeof(snrText));
    return snprintf(out, cap,
                    "leave fired=%u why=%s start=%s speed=%s t=%u fired_n=%u points=%u "
                    "unconfirmed_n=%u confirmFrames=%u confirmHits=%u confirmBins=%s "
                    "confirmSnr=%s",
                    (unsigned)leave->fired, l3_leave_why_name(leave->why), startText,
                    speedText, (unsigned)leave->impactTimestampUs,
                    (unsigned)leave->counters[L3_LEAVE_WHY_FIRED], (unsigned)leave->points,
                    (unsigned)leave->counters[L3_LEAVE_WHY_UNCONFIRMED],
                    (unsigned)leave->cfg.confirmFrames, (unsigned)leave->cfg.confirmHits,
                    binsText, snrText);
}
