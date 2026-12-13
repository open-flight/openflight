/* See l3_outward.h. Mirrors openflight.iwr6843.outward_line step for step. */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "l3_outward.h"
#include "l3_text.h"

void l3_outward_cfg_defaults(l3_outward_cfg_t *cfg)
{
    memset(cfg, 0, sizeof(*cfg));
    cfg->minMps = 10.0F;          /* the slowest chip (the ball tracker's minDepartureMps) */
    cfg->maxMps = 90.0F;
    cfg->reachM = 1.0F;           /* beyond any follow-through */
    cfg->stepBinsPerFrame = 0.2F;
    cfg->thresholdDb = 3.0F;      /* 0 of 71 labelled shots under it, 5 of 5 no-ball swings */
    cfg->binWidthM = 6.0F / 128.0F;
    cfg->startMinBins = 1U;
    cfg->startMaxBins = 8U;
    cfg->minPoints = 4U;
}

void l3_outward_reset(l3_outward_t *outward, const l3_outward_cfg_t *cfg, uint32_t teeBin)
{
    outward->cfg = *cfg;
    outward->teeBin = teeBin;
    outward->frames = 0U;
    outward->gridFirst = UINT32_MAX;
    outward->gridEnd = 0U;
}

uint32_t l3_outward_span(const l3_outward_t *outward, uint32_t windowFirst, uint32_t windowCount,
                         uint32_t *first)
{
    uint32_t lo = (windowFirst > outward->teeBin) ? windowFirst : outward->teeBin;
    uint32_t end = windowFirst + windowCount;
    uint32_t gridEnd = outward->teeBin + L3_OUTWARD_BINS;

    if (end > gridEnd) {
        end = gridEnd;
    }
    *first = lo;
    return (end > lo) ? end - lo : 0U;
}

/* 10 log10(energy) in hundredths, EMPTY at or below the power floor. */
static int16_t l3_outward_centi_db(float energy)
{
    float centi;

    if (!(energy > L3_OUTWARD_POWER_FLOOR)) {
        return L3_OUTWARD_EMPTY;
    }
    centi = 1000.0F * log10f(energy);
    if (centi > 32767.0F) {
        centi = 32767.0F;
    }
    return (int16_t)((centi >= 0.0F) ? centi + 0.5F : centi - 0.5F);
}

int32_t l3_outward_push(l3_outward_t *outward, uint32_t windowFirst, uint32_t windowCount,
                        uint32_t firstBin, const float *energy, uint32_t count)
{
    int16_t *row;
    uint32_t k;

    if (outward->frames >= L3_OUTWARD_MAX_FRAMES) {
        return -1;
    }
    row = outward->centiDb[outward->frames];
    for (k = 0U; k < L3_OUTWARD_BINS; k++) {
        row[k] = L3_OUTWARD_EMPTY;
    }
    for (k = 0U; k < count; k++) {
        uint32_t bin = firstBin + k;

        if (bin >= outward->teeBin && bin - outward->teeBin < L3_OUTWARD_BINS) {
            row[bin - outward->teeBin] = l3_outward_centi_db(energy[k]);
        }
    }
    if (windowCount > 0U) {
        if (windowFirst < outward->gridFirst) {
            outward->gridFirst = windowFirst;
        }
        if (windowFirst + windowCount > outward->gridEnd) {
            outward->gridEnd = windowFirst + windowCount;
        }
    }
    outward->frames++;
    return 0;
}

/* numpy's median of n values (sorted in place): the middle one, or the mean
 * of the middle two. */
static float l3_outward_median(int16_t *values, uint32_t n)
{
    uint32_t i;

    for (i = 1U; i < n; i++) {
        int16_t v = values[i];
        uint32_t j = i;

        while (j > 0U && values[j - 1U] > v) {
            values[j] = values[j - 1U];
            j--;
        }
        values[j] = v;
    }
    if (n % 2U) {
        return (float)values[n / 2U];
    }
    return 0.5F * ((float)values[n / 2U - 1U] + (float)values[n / 2U]);
}

/* numpy's rint: to the nearest, ties to even. */
static double l3_outward_rint(double x)
{
    double f = floor(x);
    double d = x - f;

    if (d > 0.5) {
        return f + 1.0;
    }
    if (d < 0.5) {
        return f;
    }
    return (fmod(f, 2.0) == 0.0) ? f : f + 1.0;
}

/* The grid into each cell's local excess: its excess over its bin's median
 * across the frames, the best of +-1 bin (outward_line._local_excess). Bins
 * left of column 0 are never on a line, so the first column's left
 * neighbour counts as empty. */
static void l3_outward_local_excess(l3_outward_t *outward)
{
    int16_t column[L3_OUTWARD_MAX_FRAMES];
    int16_t floorDb[L3_OUTWARD_BINS];
    uint8_t hasFloor[L3_OUTWARD_BINS];
    uint32_t frames = outward->frames;
    uint32_t f;
    uint32_t c;

    for (c = 0U; c < L3_OUTWARD_BINS; c++) {
        uint32_t n = 0U;

        for (f = 0U; f < frames; f++) {
            if (outward->centiDb[f][c] != L3_OUTWARD_EMPTY) {
                column[n++] = outward->centiDb[f][c];
            }
        }
        hasFloor[c] = (n > 0U) ? 1U : 0U;
        /* A median of hundredths is a whole or a half hundredth: held
         * rounded down, which the excess keeps within half a hundredth. */
        floorDb[c] = (n > 0U) ? (int16_t)floorf(l3_outward_median(column, n)) : 0;
    }
    for (f = 0U; f < frames; f++) {
        int16_t *row = outward->centiDb[f];
        int32_t previous = INT32_MIN;  /* the left neighbour's excess, before it is replaced */
        int32_t here;

        here = (row[0] != L3_OUTWARD_EMPTY && hasFloor[0]) ? (int32_t)row[0] - floorDb[0]
                                                            : INT32_MIN;
        for (c = 0U; c < L3_OUTWARD_BINS; c++) {
            int32_t next = INT32_MIN;
            int32_t best = previous;

            if (c + 1U < L3_OUTWARD_BINS && row[c + 1U] != L3_OUTWARD_EMPTY &&
                hasFloor[c + 1U]) {
                next = (int32_t)row[c + 1U] - floorDb[c + 1U];
            }
            if (here > best) {
                best = here;
            }
            if (next > best) {
                best = next;
            }
            previous = here;
            row[c] = (best == INT32_MIN) ? L3_OUTWARD_EMPTY
                     : (best > 32767) ? 32767
                     : (best < -32767) ? -32767
                                       : (int16_t)best;
            here = next;
        }
    }
}

uint8_t l3_outward_search(l3_outward_t *outward, uint32_t framePeriodUs, l3_outward_line_t *line)
{
    const l3_outward_cfg_t *cfg = &outward->cfg;
    int16_t values[L3_OUTWARD_MAX_FRAMES];
    int16_t farValues[L3_OUTWARD_MAX_FRAMES];
    uint32_t frames = outward->frames;
    double toBins;
    double lo;
    double reach;
    double farBin;
    uint32_t nSpeeds;
    uint32_t first;

    memset(line, 0, sizeof(*line));
    line->scoreDb = L3_OUTWARD_NO_SCORE;
    if (frames == 0U || framePeriodUs == 0U || !(cfg->binWidthM > 0.0F) ||
        outward->gridEnd <= outward->gridFirst) {
        return 1U;
    }
    l3_outward_local_excess(outward);
    toBins = ((double)framePeriodUs * 1e-6) / (double)cfg->binWidthM;
    lo = (double)cfg->minMps * toBins;
    /* np.arange(lo, hi, step): ceil((hi - lo) / step) speeds. */
    nSpeeds = (uint32_t)ceil(((double)cfg->maxMps * toBins - lo) / (double)cfg->stepBinsPerFrame);
    reach = (double)outward->teeBin + (double)cfg->reachM / (double)cfg->binWidthM;
    farBin = (double)outward->teeBin + 0.5 * (double)cfg->reachM / (double)cfg->binWidthM;
    for (first = 0U; first < frames; first++) {
        uint32_t start;

        for (start = outward->teeBin + cfg->startMinBins;
             start <= outward->teeBin + cfg->startMaxBins; start++) {
            uint32_t k;

            for (k = 0U; k < nSpeeds; k++) {
                double speed = lo + (double)k * (double)cfg->stepBinsPerFrame;
                double maxInside = -1.0;
                uint32_t inside = 0U;
                uint32_t finite = 0U;
                uint32_t farFinite = 0U;
                uint32_t f;
                float score;
                float farScore;

                for (f = first; f < frames; f++) {
                    double bin = (double)start + speed * (double)(f - first);
                    double global = l3_outward_rint(bin);
                    int16_t cell;

                    if (global < (double)outward->gridFirst || global >= (double)outward->gridEnd) {
                        continue;
                    }
                    inside++;
                    if (bin > maxInside) {
                        maxInside = bin;
                    }
                    if (global - (double)outward->teeBin >= (double)L3_OUTWARD_BINS) {
                        continue;  /* past the grid's columns: no energy held */
                    }
                    cell = outward->centiDb[f][(uint32_t)global - outward->teeBin];
                    if (cell == L3_OUTWARD_EMPTY) {
                        continue;
                    }
                    values[finite++] = cell;
                    if (bin >= farBin) {
                        farValues[farFinite++] = cell;
                    }
                }
                if (inside < cfg->minPoints || maxInside < reach || finite < cfg->minPoints ||
                    farFinite < 2U) {
                    continue;
                }
                score = l3_outward_median(values, finite) / 100.0F;
                farScore = l3_outward_median(farValues, farFinite) / 100.0F;
                if (farScore < score) {
                    score = farScore;
                }
                if (score > line->scoreDb) {
                    line->scoreDb = score;
                    line->found = 1U;
                    line->firstFrame = first;
                    line->startBin = start;
                    line->binsPerFrame = (float)speed;
                    line->points = inside;
                }
            }
        }
    }
    return (!line->found || line->scoreDb < cfg->thresholdDb) ? 1U : 0U;
}

int32_t l3_outward_format(const l3_outward_line_t *line, uint8_t noBall, char *buf,
                          uint32_t size)
{
    char score[16];
    char speed[16];

    if (!line->found) {
        return snprintf(buf, size, "outward no_ball=%u score=none", (unsigned)noBall);
    }
    l3_text_fixed2(line->scoreDb, score, sizeof(score));
    l3_text_fixed2(line->binsPerFrame, speed, sizeof(speed));
    return snprintf(buf, size, "outward no_ball=%u score=%s frame=%u bin=%u speed=%s points=%u",
                    (unsigned)noBall, score, (unsigned)line->firstFrame,
                    (unsigned)line->startBin, speed, (unsigned)line->points);
}
