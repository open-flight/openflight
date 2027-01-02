/* IWR6843: what one range bin and one frame are. See l3_units.h. */
#include "l3_units.h"

static uint32_t l3_units_round(float value)
{
    uint32_t whole = (uint32_t)(value + 0.5F);

    return (whole == 0U) ? 1U : whole;
}

static uint32_t l3_units_ceil(float value)
{
    uint32_t whole = (uint32_t)value;

    if ((float)whole < value) {
        whole++;
    }
    return (whole == 0U) ? 1U : whole;
}

uint8_t l3_units_same_step(float binWidthM, float otherM)
{
    float gap = binWidthM - otherM;

    if (gap < 0.0F) {
        gap = -gap;
    }
    return (uint8_t)((otherM > 0.0F && gap <= L3_UNITS_SNAP * otherM) ? 1U : 0U);
}

void l3_units_reference(l3_units_t *units)
{
    units->binWidthM = L3_UNITS_REF_BIN_M;
    units->wavelengthM = L3_UNITS_REF_WAVELENGTH_M;
    units->framePeriodUs = L3_UNITS_REF_FRAME_US;
    units->binScale = 1.0F;
    units->frameScale = 1.0F;
}

void l3_units_set(l3_units_t *units, float binWidthM, float wavelengthM, uint32_t framePeriodUs)
{
    l3_units_reference(units);
    if (binWidthM > 0.0F && !l3_units_same_step(binWidthM, L3_UNITS_REF_BIN_M)) {
        units->binWidthM = binWidthM;
        units->binScale = L3_UNITS_REF_BIN_M / binWidthM;
    }
    if (wavelengthM > 0.0F && !l3_units_same_step(wavelengthM, L3_UNITS_REF_WAVELENGTH_M)) {
        units->wavelengthM = wavelengthM;
    }
    if (framePeriodUs > 0U) {
        units->framePeriodUs = framePeriodUs;
        if (framePeriodUs > L3_UNITS_FRAME_KEEP_US) {
            units->frameScale = (float)L3_UNITS_REF_FRAME_US / (float)framePeriodUs;
        }
    }
}

float l3_units_bins(const l3_units_t *units, float referenceBins)
{
    return referenceBins * units->binScale;
}

uint32_t l3_units_bin_count(const l3_units_t *units, uint32_t referenceBins)
{
    return l3_units_round((float)referenceBins * units->binScale);
}

float l3_units_bins_per_frame(const l3_units_t *units, float referenceBinsPerFrame)
{
    return referenceBinsPerFrame * units->binScale / units->frameScale;
}

uint32_t l3_units_frames(const l3_units_t *units, uint32_t referenceFrames)
{
    return l3_units_round((float)referenceFrames * units->frameScale);
}

uint32_t l3_units_points(const l3_units_t *units, uint32_t referencePoints)
{
    uint32_t points;

    if (referencePoints < 2U || units->frameScale == 1.0F) {
        return referencePoints;
    }
    points = 1U + l3_units_ceil((float)(referencePoints - 1U) * units->frameScale);
    return (points < L3_UNITS_MIN_POINTS) ? L3_UNITS_MIN_POINTS : points;
}

float l3_units_tolerance_m(const l3_units_t *units, float referenceM)
{
    return referenceM / units->binScale;
}

float l3_units_doppler_period(const l3_units_t *units, float loopPeriodS)
{
    if (!(units->wavelengthM > 0.0F)) {
        return loopPeriodS;
    }
    return loopPeriodS * (L3_UNITS_REF_WAVELENGTH_M / units->wavelengthM);
}

void l3_units_trig(const l3_units_t *units, l3_trig_cfg_t *cfg)
{
    cfg->approachBins = l3_units_bin_count(units, cfg->approachBins);
    cfg->pastBins = l3_units_bin_count(units, cfg->pastBins);
    /* The region reaches further short of the ball than past it
     * (l3_trig_cfg_check); rounding must not level the two. */
    if (cfg->approachBins <= cfg->pastBins) {
        cfg->approachBins = cfg->pastBins + 1U;
    }
}

void l3_units_scan(const l3_units_t *units, l3_scan_cfg_t *cfg)
{
    float beyond = (float)cfg->leaveBins - L3_UNITS_LEAVE_STEP_BINS;

    cfg->clubBins = l3_units_bin_count(units, cfg->clubBins);
    if (beyond < 0.0F) {
        beyond = 0.0F;
    }
    cfg->leaveBins = l3_units_ceil(l3_units_bins(units, beyond) +
                                   l3_units_bins_per_frame(units, L3_UNITS_LEAVE_STEP_BINS));
}

void l3_units_track(const l3_units_t *units, l3_track_cfg_t *cfg)
{
    cfg->binWidthM = units->binWidthM;
    cfg->gateBins = l3_units_bins_per_frame(units, cfg->gateBins);
    cfg->acquireMinStepBins = l3_units_bins_per_frame(units, cfg->acquireMinStepBins);
    cfg->acquireMaxStepBins = l3_units_bins_per_frame(units, cfg->acquireMaxStepBins);
    cfg->acquireExpectedStepBins = l3_units_bins_per_frame(units, cfg->acquireExpectedStepBins);
    cfg->maxAngleResidualM = l3_units_tolerance_m(units, cfg->maxAngleResidualM);
}

void l3_units_ball(const l3_units_t *units, l3_ball_track_cfg_t *cfg)
{
    cfg->core.binWidthM = units->binWidthM;
    cfg->core.gateBins = l3_units_bins_per_frame(units, cfg->core.gateBins);
    cfg->core.maxAngleResidualM = l3_units_tolerance_m(units, cfg->core.maxAngleResidualM);
    cfg->originGateBins = l3_units_bins_per_frame(units, cfg->originGateBins);
#if L3_BALL_HYPOTHESES
    cfg->hyps.spawnBehindM = l3_units_tolerance_m(units, cfg->hyps.spawnBehindM);
    cfg->hyps.gateM = l3_units_tolerance_m(units, cfg->hyps.gateM);
    cfg->hyps.rangeNoiseM = l3_units_tolerance_m(units, cfg->hyps.rangeNoiseM);
#endif
#if L3_BALL_RECOVER
    cfg->rec.gateM = l3_units_tolerance_m(units, cfg->rec.gateM);
#endif
}

void l3_units_leave(const l3_units_t *units, l3_leave_cfg_t *cfg)
{
    l3_leave_cfg_t reference;

    l3_leave_cfg_defaults(&reference);
    cfg->binWidthM = units->binWidthM;
    /* The first return lies this far beyond the band: one frame of the ball. */
    cfg->startBins = l3_units_bins_per_frame(units, reference.startBins);
    cfg->clubNearBins = l3_units_bins(units, reference.clubNearBins);
    cfg->clubHoldFrames = l3_units_frames(units, reference.clubHoldFrames);
}

void l3_units_fit(const l3_units_t *units, l3_impact_fit_cfg_t *cfg)
{
    l3_impact_fit_cfg_t reference;

    l3_impact_fit_cfg_defaults(&reference);
    cfg->binWidthM = units->binWidthM;
    cfg->bandSearchBins = l3_units_bins(units, reference.bandSearchBins);
}
