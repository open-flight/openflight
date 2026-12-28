/* IWR6843 self-trigger near misses (#427). See l3_nearmiss.h. */
#include <stdio.h>
#include <string.h>

#include "l3_nearmiss.h"
#include "l3_text.h"

#define L3_NEARMISS_MIN_POINTS 3U /* the fit's own minimum: fewer is no line to judge */
#define L3_NEARMISS_MIN_RUN    2U /* one point alone is what noise acquires */

static const char *const gRangeNames[L3_NEARMISS_RANGE_COUNT] = {
    "none", "no_approach", "no_line", "few_points", "passed", "pending",
};

static const char *const gLeaveNames[L3_NEARMISS_LEAVE_COUNT] = {
    "none", "unconfirmed", "confirming",
};

static const char *const gRuleNames[L3_NEARMISS_RULE_COUNT] = {
    "none", "range", "leave",
};

void l3_nearmiss_cfg_defaults(l3_nearmiss_cfg_t *cfg)
{
    /* 128 ms at 2 ms frames: the backswing's crossing, 0.77-0.92 s before
     * impact on 2026-12-25, is a swing of its own. */
    cfg->idleFrames = 64U;
}

void l3_nearmiss_init(l3_nearmiss_t *nm, const l3_nearmiss_cfg_t *cfg)
{
    memset(nm, 0, sizeof(*nm));
    if (cfg != NULL) {
        nm->cfg = *cfg;
    } else {
        l3_nearmiss_cfg_defaults(&nm->cfg);
    }
}

const char *l3_nearmiss_range_name(uint8_t why)
{
    return (why < L3_NEARMISS_RANGE_COUNT) ? gRangeNames[why] : "?";
}

const char *l3_nearmiss_leave_name(uint8_t why)
{
    return (why < L3_NEARMISS_LEAVE_COUNT) ? gLeaveNames[why] : "?";
}

const char *l3_nearmiss_rule_name(uint8_t rule)
{
    return (rule < L3_NEARMISS_RULE_COUNT) ? gRuleNames[rule] : "?";
}

uint8_t l3_nearmiss_rule(const l3_nearmiss_rec_t *rec)
{
    if (rec->leaveWhy != L3_NEARMISS_LEAVE_NONE && rec->rangeWhy < L3_NEARMISS_RANGE_PASSED) {
        return L3_NEARMISS_RULE_LEAVE;
    }
    if (rec->rangeWhy != L3_NEARMISS_RANGE_NONE) {
        return L3_NEARMISS_RULE_RANGE;
    }
    return (rec->leaveWhy != L3_NEARMISS_LEAVE_NONE) ? L3_NEARMISS_RULE_LEAVE
                                                      : L3_NEARMISS_RULE_NONE;
}

void l3_nearmiss_club_point(l3_nearmiss_t *nm, float rangeBin, float snr, uint32_t points)
{
    nm->clubBin = rangeBin;
    nm->clubSnr = snr;
    nm->clubRun = (points > 255U) ? 255U : (uint8_t)points;
}

/* Passed and pending are as close as each other. */
static uint32_t l3_nearmiss_range_rank(uint8_t why)
{
    return (why == L3_NEARMISS_RANGE_PENDING) ? (uint32_t)L3_NEARMISS_RANGE_PASSED
                                               : (uint32_t)why;
}

/* How far the range rules got this frame; run is the club track's points
 * when it took one this frame, else 0. */
static uint8_t l3_nearmiss_range_why(const l3_fit_estimate_t *clubIn, const l3_impact_t *impact,
                                     uint8_t run)
{
    /* A track that took a point but gives no approach line to judge: too
     * short, or moving away (the backswing, the follow through). */
    uint8_t none = (run >= L3_NEARMISS_MIN_RUN) ? L3_NEARMISS_RANGE_NO_APPROACH
                                                 : L3_NEARMISS_RANGE_NONE;

    if (clubIn == NULL || impact == NULL || clubIn->points < L3_NEARMISS_MIN_POINTS) {
        return none;
    }
    if (clubIn->why != L3_FIT_WHY_OK) {
        return (clubIn->why == L3_FIT_WHY_SPEED_BOUNDS || clubIn->why == L3_FIT_WHY_NONFINITE ||
                clubIn->why == L3_FIT_WHY_UNCERTAIN)
                   ? L3_NEARMISS_RANGE_NO_LINE
                   : none;
    }
    switch (impact->why) {
    case L3_IMPACT_WHY_NO_DELIVERY:
        return L3_NEARMISS_RANGE_FEW_POINTS; /* usable, so only minPoints refused it */
    case L3_IMPACT_WHY_PENDING:
        return L3_NEARMISS_RANGE_PENDING;
    case L3_IMPACT_WHY_PASSED:
        return L3_NEARMISS_RANGE_PASSED;
    default:
        return none;
    }
}

/* A swing that got no further than a club track without an approach line. */
static uint8_t l3_nearmiss_weak(const l3_nearmiss_rec_t *rec)
{
    return (uint8_t)(rec->rangeWhy <= L3_NEARMISS_RANGE_NO_APPROACH &&
                     rec->leaveWhy == L3_NEARMISS_LEAVE_NONE);
}

static void l3_nearmiss_close(l3_nearmiss_t *nm)
{
    uint32_t index;

    if (!nm->open) {
        return;
    }
    /* A weak swing takes the place of a weak one before it: noise and
     * backswings do not push the swings that came close out of the log. */
    if (!(nm->kept > 0U && l3_nearmiss_weak(&nm->cur) && l3_nearmiss_weak(&nm->rec[0]))) {
        for (index = L3_NEARMISS_KEEP - 1U; index > 0U; index--) {
            nm->rec[index] = nm->rec[index - 1U];
        }
        if (nm->kept < L3_NEARMISS_KEEP) {
            nm->kept++;
        }
    }
    nm->rec[0] = nm->cur;
    nm->count++;
    nm->open = 0U;
}

static void l3_nearmiss_open(l3_nearmiss_t *nm)
{
    if (!nm->open) {
        memset(&nm->cur, 0, sizeof(nm->cur));
        nm->open = 1U;
    }
}

void l3_nearmiss_observe(l3_nearmiss_t *nm, const l3_fit_estimate_t *clubIn,
                         const l3_impact_t *impact, const l3_leave_t *leave, float needSnr)
{
    uint8_t run = nm->clubRun;
    uint8_t rangeWhy = l3_nearmiss_range_why(clubIn, impact, run);
    uint8_t offered = 0U; /* the swing goes on */
    uint8_t closer = 0U;  /* ... and the record took this frame */

    nm->clubRun = 0U;
    nm->ticks++;
    if (nm->open && nm->ticks - nm->lastTick > nm->cfg.idleFrames) {
        l3_nearmiss_close(nm);
    }
    if (rangeWhy != L3_NEARMISS_RANGE_NONE) {
        l3_nearmiss_open(nm);
        offered = 1U;
        if (l3_nearmiss_range_rank(rangeWhy) >= l3_nearmiss_range_rank(nm->cur.rangeWhy)) {
            uint8_t line = (uint8_t)(rangeWhy > L3_NEARMISS_RANGE_NO_APPROACH);

            nm->cur.rangeWhy = rangeWhy;
            nm->cur.fitWhy = (clubIn != NULL) ? clubIn->why : (uint8_t)L3_FIT_WHY_MISSING;
            nm->cur.clubPoints =
                !line ? run : ((clubIn->points > 255U) ? 255U : (uint8_t)clubIn->points);
            nm->cur.clubBin = nm->clubBin;
            nm->cur.clubSnr = nm->clubSnr;
            nm->cur.clubNeed = needSnr;
            nm->cur.clubMps = line ? clubIn->speedMps : 0.0F;
            nm->cur.offsetS = (rangeWhy >= L3_NEARMISS_RANGE_PASSED) ? impact->offsetS : 0.0F;
            closer = 1U;
        }
    }
    if (leave != NULL && leave->confirming && leave->points > 0U) {
        const l3_target_obs_t *newest = &leave->point[leave->points - 1U];

        l3_nearmiss_open(nm);
        offered = 1U;
        if (nm->cur.leaveWhy == L3_NEARMISS_LEAVE_NONE || leave->confirmHit >= nm->cur.ballHits) {
            nm->cur.leaveWhy = L3_NEARMISS_LEAVE_CONFIRMING;
            nm->cur.ballPoints = (uint8_t)leave->points;
            nm->cur.ballHits = leave->confirmHit;
            nm->cur.ballBin = newest->rangeBin;
            nm->cur.ballSnr = newest->snr;
            nm->cur.ballNeed = leave->cfg.confirmSnr;
            nm->cur.ballMps = leave->speedMps;
            closer = 1U;
        }
    } else if (leave != NULL && leave->why == L3_LEAVE_WHY_UNCONFIRMED && nm->open &&
               nm->cur.leaveWhy == L3_NEARMISS_LEAVE_CONFIRMING) {
        /* Dropped this frame: the rule has already forgotten its points. */
        nm->cur.leaveWhy = L3_NEARMISS_LEAVE_UNCONFIRMED;
        closer = 1U;
        offered = 1U;
    }
    if (offered) {
        nm->lastTick = nm->ticks;
    }
    if (closer) {
        nm->cur.tick = nm->ticks;
    }
}

void l3_nearmiss_fired(l3_nearmiss_t *nm)
{
    nm->open = 0U;
    nm->clubRun = 0U;
}

uint32_t l3_nearmiss_records(const l3_nearmiss_t *nm)
{
    return nm->kept + (nm->open ? 1U : 0U);
}

const l3_nearmiss_rec_t *l3_nearmiss_record(const l3_nearmiss_t *nm, uint32_t index)
{
    if (nm->open) {
        if (index == 0U) {
            return &nm->cur;
        }
        index--;
    }
    return (index < nm->kept) ? &nm->rec[index] : NULL;
}

int32_t l3_nearmiss_format(const l3_nearmiss_t *nm, char *out, uint32_t cap)
{
    return snprintf(out, cap, "nearmiss n=%u held=%u", (unsigned)nm->count,
                    (unsigned)l3_nearmiss_records(nm));
}

int32_t l3_nearmiss_format_record(const l3_nearmiss_t *nm, uint32_t index, uint32_t framePeriodUs,
                                  char *out, uint32_t cap)
{
    const l3_nearmiss_rec_t *rec = l3_nearmiss_record(nm, index);
    uint32_t ageFrames;

    if (rec == NULL) {
        return 0;
    }
    ageFrames = nm->ticks - rec->tick;
    /* Whole milliseconds in 32 bits: the thousands of frames and the rest apart. */
    return snprintf(out, cap, "nearmiss i=%u open=%u agems=%u rule=%s", (unsigned)index,
                    (unsigned)((nm->open && index == 0U) ? 1U : 0U),
                    (unsigned)((ageFrames / 1000U) * framePeriodUs +
                               ((ageFrames % 1000U) * framePeriodUs) / 1000U),
                    l3_nearmiss_rule_name(l3_nearmiss_rule(rec)));
}

int32_t l3_nearmiss_format_range(const l3_nearmiss_t *nm, uint32_t index, char *out,
                                 uint32_t cap)
{
    const l3_nearmiss_rec_t *rec = l3_nearmiss_record(nm, index);
    char binText[16];
    char snrText[16];
    char needText[16];
    char mpsText[16];
    char offsetText[16];

    if (rec == NULL) {
        return 0;
    }
    l3_text_fixed2(rec->clubBin, binText, sizeof(binText));
    l3_text_fixed2(rec->clubSnr, snrText, sizeof(snrText));
    l3_text_fixed2(rec->clubNeed, needText, sizeof(needText));
    l3_text_fixed2(rec->clubMps, mpsText, sizeof(mpsText));
    l3_text_fixed2(rec->offsetS * 1000.0F, offsetText, sizeof(offsetText));
    return snprintf(out, cap,
                    "nearrange i=%u why=%s fit=%s points=%u bin=%s snr=%s need=%s mps=%s "
                    "offsetms=%s",
                    (unsigned)index, l3_nearmiss_range_name(rec->rangeWhy),
                    l3_impact_fit_why_name(rec->fitWhy), (unsigned)rec->clubPoints, binText,
                    snrText, needText, mpsText, offsetText);
}

int32_t l3_nearmiss_format_leave(const l3_nearmiss_t *nm, uint32_t index, char *out,
                                 uint32_t cap)
{
    const l3_nearmiss_rec_t *rec = l3_nearmiss_record(nm, index);
    char binText[16];
    char snrText[16];
    char needText[16];
    char mpsText[16];

    if (rec == NULL) {
        return 0;
    }
    l3_text_fixed2(rec->ballBin, binText, sizeof(binText));
    l3_text_fixed2(rec->ballSnr, snrText, sizeof(snrText));
    l3_text_fixed2(rec->ballNeed, needText, sizeof(needText));
    l3_text_fixed2(rec->ballMps, mpsText, sizeof(mpsText));
    return snprintf(out, cap, "nearleave i=%u why=%s points=%u hits=%u bin=%s snr=%s need=%s mps=%s",
                    (unsigned)index, l3_nearmiss_leave_name(rec->leaveWhy),
                    (unsigned)rec->ballPoints, (unsigned)rec->ballHits, binText, snrText,
                    needText, mpsText);
}
