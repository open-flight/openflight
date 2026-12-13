/* IWR6843 no-ball verdict: did anything leave the tee outward at ball speed? (#425)
 *
 * An air swing fires the self-trigger as a shot does: it fires on the club
 * reaching the tee, no ball needed. This module holds, for each frame of a
 * frozen capture, the burst-MTI residual energy (l3_verticalResidual) of the
 * bins from the tee outward, where still returns (the golfer, the tee, the
 * resting club) cancel, and searches that range x time grid for a line that
 * leaves within startMaxBins of the tee, moves outward at a ball's speed and
 * reaches reachM past the tee: a club's follow-through slows within a metre,
 * a ball keeps going.
 *
 * A line's score is its median excess, in dB, over each bin's median across
 * the frames (that bin's own floor), taking the best of +-1 bin per frame. The
 * median, not the mean: a line through a few strong points (a follow-through
 * that stops, a walker's trail it crosses) is elevated at those points only, a
 * ball's all along. The far half of the line (beyond half the reach) must
 * stand out on its own too. No line at thresholdDb or over is no_ball.
 *
 * It is the replay prototype (openflight.iwr6843.outward_line) in C, cell for
 * cell, with the grid held in hundredths of a dB. The prototype called none of
 * 71 labelled real shots no_ball and all 5 labelled no-ball swings.
 *
 * The board scores the grid from the frozen ring, after the shot, on request
 * ("triggerLog outward"): about 48-73 us a bin, far too much for the live
 * frames. Pure C, no hardware.
 */
#ifndef L3_OUTWARD_H
#define L3_OUTWARD_H

#include <stdint.h>

/* Frames held: the captures so far keep at most 36. */
#define L3_OUTWARD_MAX_FRAMES 40U
/* Bins held, from the tee outward: the frame windows reach at most 86 past it. */
#define L3_OUTWARD_BINS 96U
/* A cell with no energy (outside the frame's window, or at the power floor). */
#define L3_OUTWARD_EMPTY INT16_MIN
/* Energy at or below this is no return (the viewer's _POWER_FLOOR). */
#define L3_OUTWARD_POWER_FLOOR 1.0F

typedef struct {
    float minMps;            /* the slowest chip leaves faster than this */
    float maxMps;            /* well past any ball */
    float reachM;            /* past any follow-through */
    float stepBinsPerFrame;  /* the speed search's step */
    float thresholdDb;       /* a line under this is no line */
    float binWidthM;         /* range bin width */
    uint32_t startMinBins;   /* the line starts this many bins beyond the tee ... */
    uint32_t startMaxBins;   /* ... up to this many */
    uint32_t minPoints;      /* scored points a line needs */
} l3_outward_cfg_t;

typedef struct {
    float scoreDb;           /* L3_OUTWARD_NO_SCORE when no line fits */
    float binsPerFrame;
    uint32_t found;          /* 1 when a line fitted at all */
    uint32_t firstFrame;     /* the row it starts on */
    uint32_t startBin;       /* global bin */
    uint32_t points;         /* its cells inside the grid */
} l3_outward_line_t;

#define L3_OUTWARD_NO_SCORE (-1.0e30F)

typedef struct {
    l3_outward_cfg_t cfg;
    uint32_t teeBin;         /* global bin of column 0 */
    uint32_t frames;         /* rows pushed */
    uint32_t gridFirst;      /* the frame windows' union: first global bin ... */
    uint32_t gridEnd;        /* ... and one past the last */
    /* Hundredths of a dB; L3_OUTWARD_EMPTY where nothing was scored. */
    int16_t centiDb[L3_OUTWARD_MAX_FRAMES][L3_OUTWARD_BINS];
} l3_outward_t;

void l3_outward_cfg_defaults(l3_outward_cfg_t *cfg);
/* Start a grid at teeBin. */
void l3_outward_reset(l3_outward_t *outward, const l3_outward_cfg_t *cfg, uint32_t teeBin);
/* The bins of a frame's window [windowFirst, windowFirst + windowCount) that
 * fall in the grid, as a global first bin and a count; 0 when none. */
uint32_t l3_outward_span(const l3_outward_t *outward, uint32_t windowFirst, uint32_t windowCount,
                         uint32_t *first);
/* One frame: its window, and the linear residual energies of the span
 * l3_outward_span gave (count of them from firstBin). 0 when kept, -1 when
 * the grid is full. */
int32_t l3_outward_push(l3_outward_t *outward, uint32_t windowFirst, uint32_t windowCount,
                        uint32_t firstBin, const float *energy, uint32_t count);
/* The best line over the rows pushed (frames framePeriodUs apart). Returns 1
 * when that is no ball: no line, or one under thresholdDb. Rewrites the grid
 * (into each cell's local excess): search once per reset. */
uint8_t l3_outward_search(l3_outward_t *outward, uint32_t framePeriodUs, l3_outward_line_t *line);
/* "outward no_ball=<0|1> score=<dB> frame=<f> bin=<b> speed=<bins/frame> points=<n>". */
int32_t l3_outward_format(const l3_outward_line_t *line, uint8_t noBall, char *buf,
                          uint32_t size);

#endif /* L3_OUTWARD_H */
