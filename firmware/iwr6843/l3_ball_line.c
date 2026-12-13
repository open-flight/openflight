/* See l3_ball_line.h. */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "l3_ball_line.h"
#include "l3_text.h"

#define L3_BALL_LINE_TWO_PI 6.28318530717958647692F

void l3_ball_line_cfg_defaults(l3_ball_line_cfg_t *cfg)
{
    memset(cfg, 0, sizeof(*cfg));
    cfg->minPoints = 6U;           /* the launch fit's own count */
    cfg->minCoherent = 4U;
    cfg->minCoherentShare = 0.6F;  /* 184 of 196 labelled balls keep 0.8; a club's approach 0.25 */
    cfg->coherentTolMps = 1.0F;
    cfg->maxOffsetMps = 4.5F;      /* a quarter of the 18 m/s alias span */
    cfg->agreeMps = 4.5F;          /* the same alias class as the line */
}

void l3_ball_line_reset(l3_ball_line_t *ballLine, const l3_ball_line_cfg_t *cfg)
{
    ballLine->cfg = *cfg;
    ballLine->count = 0U;
    ballLine->coherent = 0U;
    ballLine->rateMps = 0.0F;
    ballLine->offsetMps = 0.0F;
    ballLine->speedMps = 0.0F;
    ballLine->why = L3_BALL_LINE_WHY_NONE;
}

uint32_t l3_ball_line_cell(const l3_outward_line_t *line, uint32_t row, uint32_t *cell)
{
    double bin;

    if (!line->found || row < line->firstFrame) {
        return 0U;
    }
    /* The search's own cell: l3_outward_search rounds half to even. */
    bin = (double)line->startBin + (double)line->binsPerFrame * (double)(row - line->firstFrame);
    bin = rint(bin);
    if (bin < 0.0 || bin > 255.0) {
        return 0U;
    }
    *cell = (uint32_t)bin;
    return 1U;
}

uint32_t l3_ball_line_span(uint32_t cell, uint32_t windowFirst, uint32_t windowCount,
                           uint32_t *first)
{
    uint32_t lo = (cell > L3_BALL_LINE_HALF) ? cell - L3_BALL_LINE_HALF : 0U;
    uint32_t end = cell + L3_BALL_LINE_HALF + 1U;
    uint32_t windowEnd = windowFirst + windowCount;

    if (cell < windowFirst || cell >= windowEnd) {
        return 0U;
    }
    if (lo < windowFirst) {
        lo = windowFirst;
    }
    if (end > windowEnd) {
        end = windowEnd;
    }
    *first = lo;
    return end - lo;
}

uint32_t l3_ball_line_push(l3_ball_line_t *ballLine, const l3_obs_params_t *params,
                           uint32_t frame, uint32_t timestampUs, uint32_t cell,
                           uint32_t firstBin, const l3_bin_obs_t *obs, uint32_t count)
{
    l3_target_obs_t targets[2U * L3_BALL_LINE_HALF + 1U];
    l3_obs_params_t all = *params;
    l3_ball_line_point_t *point;
    uint32_t found;
    uint32_t i;

    if (ballLine->count >= L3_BALL_LINE_POINTS || count == 0U ||
        count > 2U * L3_BALL_LINE_HALF + 1U) {
        return 0U;
    }
    all.snr = L3_BALL_LINE_SNR;
    found = l3_obs_extract(&all, frame, timestampUs, firstBin, obs, count, L3_BALL_LINE_FLOOR,
                           targets, 2U * L3_BALL_LINE_HALF + 1U);
    /* Strongest first: the first within a bin of the cell is the line's. */
    for (i = 0U; i < found; i++) {
        uint32_t peak = targets[i].peakBin;
        uint32_t off = (peak > cell) ? peak - cell : cell - peak;

        if (off <= L3_BALL_LINE_NEAR) {
            break;
        }
    }
    if (i == found) {
        return 0U;
    }
    point = &ballLine->points[ballLine->count++];
    point->frame = frame;
    point->timestampUs = timestampUs;
    point->rangeBin = targets[i].rangeBin;
    point->dopplerAliasMps = targets[i].dopplerAliasMps;
    point->dopplerPhaseRad = targets[i].dopplerPhaseRad;
    point->energy = targets[i].energy;
    point->coherence = targets[i].coherence;
    point->confidence = targets[i].confidence;
    point->peakBin = targets[i].peakBin;
    point->coherent = 0U;
    return 1U;
}

/* value on the alias circle, signed: within half a span of zero.
 * (l3_track_wrapped_diff is the absolute distance.) */
static float l3_ball_line_wrap(float value, float span)
{
    return value - span * floorf(value / span + 0.5F);
}

/* The median of n values (the mean of the middle two when n is even);
 * values is sorted in place. */
static float l3_ball_line_median(float *values, uint32_t n)
{
    uint32_t i;

    for (i = 1U; i < n; i++) {
        float value = values[i];
        uint32_t j = i;

        while (j > 0U && values[j - 1U] > value) {
            values[j] = values[j - 1U];
            j--;
        }
        values[j] = value;
    }
    return (n & 1U) ? values[n / 2U] : 0.5F * (values[n / 2U - 1U] + values[n / 2U]);
}

/* The range rate over the points (every one, or only those flagged coherent),
 * their Dopplers' centre about it, and then every point flagged coherent or
 * not. 0, nothing changed, when those points cannot give a rate. */
static uint32_t l3_ball_line_measure(l3_ball_line_t *ballLine, float binWidthM,
                                     float velocitySpanMps, uint8_t coherentOnly)
{
    float deviation[L3_BALL_LINE_POINTS];
    uint32_t n = ballLine->count;
    uint32_t used = 0U;
    uint32_t i;
    float sumT = 0.0F;
    float sumR = 0.0F;
    float sumTT = 0.0F;
    float sumTR = 0.0F;
    float denominator;
    float rate;
    float sumSin = 0.0F;
    float sumCos = 0.0F;
    float centre;
    float offset;

    /* Least squares of range against time from the first point. */
    for (i = 0U; i < n; i++) {
        const l3_ball_line_point_t *point = &ballLine->points[i];
        float t = (float)(point->timestampUs - ballLine->points[0].timestampUs) * 1.0e-6F;
        float r = point->rangeBin * binWidthM;

        if (coherentOnly && !point->coherent) {
            continue;
        }
        sumT += t;
        sumR += r;
        sumTT += t * t;
        sumTR += t * r;
        used++;
    }
    denominator = (float)used * sumTT - sumT * sumT;
    if (used < 2U || !(denominator > 0.0F)) {
        return 0U;
    }
    rate = ((float)used * sumTR - sumT * sumR) / denominator;
    /* The Dopplers' centre on the alias circle, then the median about it: one
     * stray point does not move it. */
    for (i = 0U; i < n; i++) {
        const l3_ball_line_point_t *point = &ballLine->points[i];
        float angle = L3_BALL_LINE_TWO_PI * (point->dopplerAliasMps - rate) / velocitySpanMps;

        if (coherentOnly && !point->coherent) {
            continue;
        }
        sumSin += sinf(angle);
        sumCos += cosf(angle);
    }
    centre = atan2f(sumSin, sumCos) * velocitySpanMps / L3_BALL_LINE_TWO_PI;
    used = 0U;
    for (i = 0U; i < n; i++) {
        const l3_ball_line_point_t *point = &ballLine->points[i];

        if (coherentOnly && !point->coherent) {
            continue;
        }
        deviation[used++] = l3_ball_line_wrap(point->dopplerAliasMps - rate - centre,
                                              velocitySpanMps);
    }
    offset = l3_ball_line_wrap(centre + l3_ball_line_median(deviation, used), velocitySpanMps);
    ballLine->rateMps = rate;
    ballLine->offsetMps = offset;
    ballLine->speedMps = rate + offset;
    ballLine->coherent = 0U;
    for (i = 0U; i < n; i++) {
        l3_ball_line_point_t *point = &ballLine->points[i];
        float off = l3_ball_line_wrap(point->dopplerAliasMps - rate - offset, velocitySpanMps);

        point->coherent = (fabsf(off) <= ballLine->cfg.coherentTolMps) ? 1U : 0U;
        ballLine->coherent += point->coherent;
    }
    return 1U;
}

uint32_t l3_ball_line_judge(l3_ball_line_t *ballLine, float binWidthM, float velocitySpanMps)
{
    const l3_ball_line_cfg_t *cfg = &ballLine->cfg;
    uint32_t n = ballLine->count;
    uint32_t i;

    ballLine->coherent = 0U;
    ballLine->rateMps = 0.0F;
    ballLine->offsetMps = 0.0F;
    ballLine->speedMps = 0.0F;
    ballLine->why = L3_BALL_LINE_WHY_FEW;
    for (i = 0U; i < n; i++) {
        ballLine->points[i].coherent = 0U;
    }
    if (n < cfg->minPoints || !(binWidthM > 0.0F) || !(velocitySpanMps > 0.0F) ||
        !l3_ball_line_measure(ballLine, binWidthM, velocitySpanMps, 0U)) {
        return 0U;
    }
    /* The points that are not the mover's (the club beside the tee on the
     * line's first frames, a stray return) bend the rate: fit it again
     * through the mover's own. */
    if (ballLine->coherent >= cfg->minCoherent && ballLine->coherent < n) {
        (void)l3_ball_line_measure(ballLine, binWidthM, velocitySpanMps, 1U);
    }
    if (ballLine->coherent < cfg->minCoherent ||
        (float)ballLine->coherent < cfg->minCoherentShare * (float)n) {
        ballLine->why = L3_BALL_LINE_WHY_INCOHERENT;
        return 0U;
    }
    if (fabsf(ballLine->offsetMps) > cfg->maxOffsetMps) {
        ballLine->why = L3_BALL_LINE_WHY_OFFSET;
        return 0U;
    }
    ballLine->why = L3_BALL_LINE_WHY_NONE;
    return 1U;
}

uint32_t l3_ball_line_replaces(l3_ball_line_t *ballLine, const l3_launch_t *live)
{
    if (ballLine->why != L3_BALL_LINE_WHY_NONE || ballLine->coherent < ballLine->cfg.minCoherent ||
        !(ballLine->speedMps > 0.0F)) {
        return 0U;
    }
    /* A live launch with its vertical angle has passed the direction fit: it
     * stays when it moves at the line's speed (by its range rate or by its
     * Doppler speed), and a line of fewer than minPoints coherent points does
     * not overrule it. */
    if (live != NULL && live->speedValid && live->vlaValid &&
        (fabsf(live->radialSpeedMps - ballLine->speedMps) <= ballLine->cfg.agreeMps ||
         fabsf(live->speedMps - ballLine->speedMps) <= ballLine->cfg.agreeMps ||
         ballLine->coherent < ballLine->cfg.minPoints)) {
        ballLine->why = L3_BALL_LINE_WHY_LIVE;
        return 0U;
    }
    ballLine->why = L3_BALL_LINE_WHY_ADOPT;
    return 1U;
}

const char *l3_ball_line_why_name(uint8_t why)
{
    static const char *const names[L3_BALL_LINE_WHY_COUNT] = {
        "none", "few", "incoherent", "offset", "live", "adopt",
    };

    return (why < L3_BALL_LINE_WHY_COUNT) ? names[why] : "?";
}

int32_t l3_ball_line_format(const l3_ball_line_t *ballLine, char *out, uint32_t cap)
{
    char speed[16];
    char offset[16];

    l3_text_fixed2(ballLine->speedMps, speed, sizeof(speed));
    l3_text_fixed2(ballLine->offsetMps, offset, sizeof(offset));
    return snprintf(out, cap, "ball_line why=%s points=%u coherent=%u speed=%s offset=%s",
                    l3_ball_line_why_name(ballLine->why), (unsigned)ballLine->count,
                    (unsigned)ballLine->coherent, speed, offset);
}
