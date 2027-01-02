/* See l3_angle.h. */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "l3_angle.h"
#include "l3_text.h"

static l3_cpx_t l3_angle_mul(l3_cpx_t a, l3_cpx_t b)
{
    l3_cpx_t out;

    out.re = a.re * b.re - a.im * b.im;
    out.im = a.re * b.im + a.im * b.re;
    return out;
}

static l3_cpx_t l3_angle_conj(l3_cpx_t a)
{
    a.im = -a.im;
    return a;
}

static l3_cpx_t l3_angle_phasor(float phaseRad)
{
    l3_cpx_t out;

    out.re = cosf(phaseRad);
    out.im = sinf(phaseRad);
    return out;
}

static float l3_angle_abs(l3_cpx_t a)
{
    return sqrtf(a.re * a.re + a.im * a.im);
}

static float l3_angle_wrap(float phase)
{
    while (phase > L3_ANGLE_PI) {
        phase -= 2.0F * L3_ANGLE_PI;
    }
    while (phase < -L3_ANGLE_PI) {
        phase += 2.0F * L3_ANGLE_PI;
    }
    return phase;
}

void l3_angle_snapshot_init(l3_angle_snapshot_t *snapshot, uint32_t ntx, uint32_t nrx)
{
    memset(snapshot, 0, sizeof(*snapshot));
    snapshot->ntx = (ntx > L3_ANGLE_MAX_TX) ? L3_ANGLE_MAX_TX : ntx;
    snapshot->nrx = (nrx > L3_ANGLE_MAX_RX) ? L3_ANGLE_MAX_RX : nrx;
    snapshot->chirpPeriodS = 45.0e-6F;
}

float l3_angle_motion_phase(float radialVelocityMps, float periodS)
{
    return 4.0F * L3_ANGLE_PI * radialVelocityMps * periodS / L3_ANGLE_WAVELENGTH_M;
}

float l3_angle_chirp_phase(float lag1PhaseRad, uint32_t ntx, float radialVelocityMps,
                           float chirpPeriodS)
{
    float expected;
    float turns;

    if (ntx == 0U) {
        return 0.0F;
    }
    /* The whole turns the loop phase aliased away: the count that brings it
     * nearest the phase the velocity predicts. Rounded, not searched: a
     * 160 mph drive has turned it four times, a bounded search stops short
     * and lands on another alias class. */
    expected = l3_angle_motion_phase(radialVelocityMps, chirpPeriodS) * (float)ntx;
    turns = floorf((expected - lag1PhaseRad) / (2.0F * L3_ANGLE_PI) + 0.5F);
    return (lag1PhaseRad + 2.0F * L3_ANGLE_PI * turns) / (float)ntx;
}

float l3_angle_doppler_mps(float chirpPhaseRad, float chirpPeriodS)
{
    if (!(chirpPeriodS > 0.0F)) {
        return 0.0F;
    }
    return chirpPhaseRad * L3_ANGLE_WAVELENGTH_M / (4.0F * L3_ANGLE_PI * chirpPeriodS);
}

/* The steering rotors, in the MSS's HS-RAM section on the board
 * (mss_linker.cmd .hsramMss): DATA_RAM is full, and the program TCM is
 * mapped read-only on a flashed board. */
#if defined(__TI_COMPILER_VERSION__)
#define L3_ANGLE_TABLE_SECTION __attribute__((section(".hsramMss")))
#else
#define L3_ANGLE_TABLE_SECTION
#endif
static l3_cpx_t gSteering[L3_ANGLE_GRID_STEPS] L3_ANGLE_TABLE_SECTION;
static volatile uint8_t gSteeringReady = 0U;

void l3_angle_tables_init(void)
{
    uint32_t step;

    if (gSteeringReady) {
        return;
    }
    for (step = 0U; step < L3_ANGLE_GRID_STEPS; step++) {
        float theta = ((float)step - (float)(L3_ANGLE_GRID_STEPS - 1U) / 2.0F) *
                      L3_ANGLE_GRID_STEP_RAD;
        float phaseStep = -L3_ANGLE_PI * sinf(theta);

        gSteering[step] = l3_angle_phasor(phaseStep);
    }
    gSteeringReady = 1U;
}

int32_t l3_angle_steering_rotor(uint32_t step, l3_cpx_t *out)
{
    if (step >= L3_ANGLE_GRID_STEPS || out == NULL) {
        return -1;
    }
    l3_angle_tables_init();
    *out = gSteering[step];
    return 0;
}

float l3_angle_bartlett(const l3_cpx_t *elements, uint32_t n, float *peakRatio)
{
    float power[L3_ANGLE_GRID_STEPS];
    float total = 0.0F;
    float peak = -1.0F;
    uint32_t peakIndex = 0U;
    uint32_t step;
    float refined;

    if (n > L3_ANGLE_MAX_VIRTUAL) {
        n = L3_ANGLE_MAX_VIRTUAL;
    }
    l3_angle_tables_init();
    for (step = 0U; step < L3_ANGLE_GRID_STEPS; step++) {
        l3_cpx_t rotor = gSteering[step];
        l3_cpx_t weight;
        l3_cpx_t sum;
        uint32_t m;

        weight.re = 1.0F;
        weight.im = 0.0F;
        sum.re = 0.0F;
        sum.im = 0.0F;
        for (m = 0U; m < n; m++) {
            l3_cpx_t term = l3_angle_mul(elements[m], weight);

            sum.re += term.re;
            sum.im += term.im;
            weight = l3_angle_mul(weight, rotor);
        }
        power[step] = sum.re * sum.re + sum.im * sum.im;
        total += power[step];
        if (power[step] > peak) {
            peak = power[step];
            peakIndex = step;
        }
    }
    if (peakRatio != NULL) {
        float mean = total / (float)L3_ANGLE_GRID_STEPS;

        *peakRatio = (mean > 0.0F) ? (peak / mean) : 0.0F;
    }
    refined = (float)peakIndex;
    if (peakIndex > 0U && peakIndex < L3_ANGLE_GRID_STEPS - 1U) {
        float left = power[peakIndex - 1U];
        float right = power[peakIndex + 1U];
        float denominator = left - 2.0F * peak + right;

        if (denominator < 0.0F) {
            refined += 0.5F * (left - right) / denominator;
        }
    }
    return (refined - (float)(L3_ANGLE_GRID_STEPS - 1U) / 2.0F) * L3_ANGLE_GRID_STEP_RAD;
}

float l3_angle_confidence(float elevationPeakRatio, float azimuthCoherence, uint8_t azimuthValid)
{
    float elevation = (elevationPeakRatio - 1.0F) / (L3_ANGLE_PEAK_RATIO_FULL - 1.0F);
    float confidence;

    if (elevation < 0.0F) {
        elevation = 0.0F;
    } else if (elevation > 1.0F) {
        elevation = 1.0F;
    }
    confidence = elevation;
    if (azimuthValid) {
        float azimuth = azimuthCoherence;

        if (azimuth < 0.0F) {
            azimuth = 0.0F;
        } else if (azimuth > 1.0F) {
            azimuth = 1.0F;
        }
        if (azimuth < confidence) {
            confidence = azimuth;
        }
    }
    return confidence;
}

int32_t l3_angle_estimate(const l3_radar_cal_t *cal, const l3_angle_snapshot_t *snapshot,
                          l3_angle_obs_t *out)
{
    l3_cpx_t corrected[L3_ANGLE_MAX_CHANNELS];
    l3_cpx_t elements[L3_ANGLE_MAX_VIRTUAL];
    uint32_t ntx = snapshot->ntx;
    uint32_t nrx = snapshot->nrx;
    uint32_t txA = 0U;
    uint32_t txB = (ntx == 3U) ? 2U : 1U;
    uint32_t n;
    uint32_t tx;
    uint32_t rx;
    uint32_t m;
    float arrayElevation;

    memset(out, 0, sizeof(*out));
    if (ntx < 2U || ntx > L3_ANGLE_MAX_TX || nrx < 2U || nrx > L3_ANGLE_MAX_RX) {
        return 0;
    }
    out->chirpPhaseRad = l3_angle_chirp_phase(snapshot->lag1PhaseRad, ntx,
                                              snapshot->radialVelocityMps,
                                              snapshot->chirpPeriodS);
    /* Every TX block back to the loop's first chirp. */
    for (tx = 0U; tx < ntx; tx++) {
        l3_cpx_t undo = l3_angle_phasor(-out->chirpPhaseRad * (float)tx);

        /* Written out, not "corrected[i] = l3_angle_mul(channel[i], undo)": TI's
         * armcl 20.2.7 compiled that loop wrong. It stepped the output pointer
         * twice per channel, so half of corrected[] kept whatever the stack
         * held, and every angle the board gave up to firmware 1.1.0 was off by
         * degrees. The host build was right, so no replay showed it;
         * tests/test_iwr6843_release_image.py looks for the bad code. */
        for (rx = 0U; rx < nrx; rx++) {
            const l3_cpx_t *channel = &snapshot->channel[tx * nrx + rx];
            float re = channel->re * undo.re - channel->im * undo.im;
            float im = channel->re * undo.im + channel->im * undo.re;

            corrected[tx * nrx + rx].re = re;
            corrected[tx * nrx + rx].im = im;
        }
    }
    /* Elevation: [txA.rx0.., txB.rx0..] flipped into physical order, corrected. */
    n = 2U * nrx;
    for (m = 0U; m < n; m++) {
        uint32_t logical = n - 1U - m;
        uint32_t txIndex = (logical < nrx) ? txA : txB;
        l3_cpx_t value = corrected[txIndex * nrx + (logical % nrx)];

        if (m < cal->virtualElements) {
            l3_cpx_t correction;

            correction.re = cal->correctionRe[m];
            correction.im = cal->correctionIm[m];
            value = l3_angle_mul(value, correction);
        }
        elements[m] = value;
    }
    arrayElevation = l3_angle_bartlett(elements, n, &out->elevationPeakRatio);
    out->elevationRad = arrayElevation - cal->elevationOffsetRad;
    out->elevationValid = 1U;
    /* Azimuth: TX1 against the centre of the vertical pair, coherent over RX.
     * txA.rx and txB.rx are nrx elements apart, TX1 half way between: each
     * is brought to that midpoint with the measured elevation before the two
     * are averaged. Their plain average shrinks by cos(nrx/2 * pi sin(el)),
     * which vanishes at |el| = 14.5 degrees and flips sign beyond, throwing
     * the azimuth to the other side of boresight; the radar's pitch puts a
     * club or ball on the ground at 2 m near -14 degrees. */
    if (ntx == 3U) {
        float halfSpan = 0.5F * (float)nrx * L3_ANGLE_PI * sinf(arrayElevation);
        l3_cpx_t toMidA = l3_angle_phasor(-halfSpan);
        l3_cpx_t toMidB = l3_angle_phasor(halfSpan);
        l3_cpx_t mean;
        float phase;
        float sine;

        mean.re = 0.0F;
        mean.im = 0.0F;
        for (rx = 0U; rx < nrx; rx++) {
            l3_cpx_t reference;
            l3_cpx_t product;
            l3_cpx_t a = l3_angle_mul(corrected[txA * nrx + rx], toMidA);
            l3_cpx_t b = l3_angle_mul(corrected[txB * nrx + rx], toMidB);
            float magnitude;

            reference.re = 0.5F * (a.re + b.re);
            reference.im = 0.5F * (a.im + b.im);
            product = l3_angle_mul(l3_angle_conj(reference), corrected[1U * nrx + rx]);
            magnitude = l3_angle_abs(product);
            if (magnitude > 0.0F) {
                mean.re += product.re / magnitude;
                mean.im += product.im / magnitude;
            }
        }
        out->azimuthCoherence = l3_angle_abs(mean) / (float)nrx;
        if (out->azimuthCoherence > 0.0F) {
            phase = l3_angle_wrap(atan2f(mean.im, mean.re) - cal->azimuthOffsetRad);
            sine = phase / (2.0F * L3_ANGLE_PI * L3_ANGLE_BASELINE_LAMBDA);
            if (sine > 1.0F) {
                sine = 1.0F;
            } else if (sine < -1.0F) {
                sine = -1.0F;
            }
            /* TX1 is physically left of the centre: a target to the right
             * reads a negative phase, and azimuth is positive right. */
            out->azimuthRad = -asinf(sine);
            out->azimuthValid = 1U;
        }
    }
    out->confidence =
        l3_angle_confidence(out->elevationPeakRatio, out->azimuthCoherence, out->azimuthValid);
    return 1;
}

int32_t l3_angle_format(const l3_angle_obs_t *obs, char *out, uint32_t cap)
{
    char azText[16];
    char elText[16];
    char cohText[16];
    char peakText[16];
    char psiText[16];
    char confText[16];
    char valid[3];
    uint32_t v = 0U;

    l3_text_degrees2(obs->azimuthRad, azText, sizeof(azText));
    l3_text_degrees2(obs->elevationRad, elText, sizeof(elText));
    l3_text_fixed2(obs->azimuthCoherence, cohText, sizeof(cohText));
    l3_text_fixed(obs->elevationPeakRatio, 1U, peakText, sizeof(peakText));
    l3_text_fixed2(obs->chirpPhaseRad, psiText, sizeof(psiText));
    l3_text_fixed2(obs->confidence, confText, sizeof(confText));
    if (obs->azimuthValid) {
        valid[v++] = 'a';
    }
    if (obs->elevationValid) {
        valid[v++] = 'e';
    }
    valid[v] = '\0';
    return snprintf(out, cap, "angle az=%s el=%s coh=%s peak=%s psi=%s conf=%s valid=%s", azText,
                    elText, cohText, peakText, psiText, confText, (v > 0U) ? valid : "none");
}
