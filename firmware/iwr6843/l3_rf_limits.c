/* See l3_rf_limits.h. */
#include <stdio.h>
#include <string.h>

#include "l3_rf_limits.h"

#define SPEED_OF_LIGHT_M_S 299792458ULL

static const char *const kProfileNames[L3_RF_PROFILE_COUNT] = {"off", "wide", "paused"};

int32_t l3_rf_parse(const char *text, uint8_t *profile)
{
    uint8_t i;

    if (text == NULL || profile == NULL) {
        return -1;
    }
    for (i = 0U; i < (uint8_t)L3_RF_PROFILE_COUNT; i++) {
        if (strcmp(text, kProfileNames[i]) == 0) {
            *profile = i;
            return 0;
        }
    }
    return -1;
}

const char *l3_rf_name(uint8_t profile)
{
    return profile < (uint8_t)L3_RF_PROFILE_COUNT ? kProfileNames[profile] : "?";
}

/* The sweep's slope in Hz per microsecond, signed. */
static int64_t slope_hz_per_us(const L3RfCfg *cfg)
{
    return ((int64_t)cfg->freqSlopeConst * (int64_t)(L3_RF_SLOPE_SCALE_KHZ_US * 1000ULL)) /
           (int64_t)(1ULL << L3_RF_CODE_SHIFT);
}

static uint32_t clamp_khz(int64_t khz)
{
    if (khz < 0) {
        return 0U;
    }
    return khz > 0xFFFFFFFFLL ? 0xFFFFFFFFU : (uint32_t)khz;
}

void l3_rf_describe(const L3RfCfg *cfg, L3RfReport *report)
{
    int64_t slope;
    int64_t start;
    int64_t sampled;
    uint32_t i;

    if (report == NULL) {
        return;
    }
    memset(report, 0, sizeof(*report));
    if (cfg == NULL) {
        return;
    }
    slope = slope_hz_per_us(cfg);
    start = (int64_t)(((uint64_t)cfg->startFreqConst * L3_RF_FREQ_SCALE_KHZ) >> L3_RF_CODE_SHIFT);
    /* The 10 ns time codes over 100 are microseconds; Hz over 1000 are kHz. */
    report->startKhz = clamp_khz(start);
    report->endKhz = clamp_khz(start + (slope * (int64_t)cfg->rampEndTime) / 100000LL);
    sampled = 0;
    if (cfg->digOutSampleRate != 0U) {
        sampled = (slope * (int64_t)cfg->numAdcSamples) / (int64_t)cfg->digOutSampleRate;
    }
    report->sampledKhz = clamp_khz(sampled < 0 ? -sampled : sampled);
    report->centreKhz =
        clamp_khz(start + (slope * (int64_t)cfg->adcStartTimeConst) / 100000LL + sampled / 2);
    for (i = 0U; i < L3_RF_MAX_TX; i++) {
        report->backoffDb[i] = (uint8_t)((cfg->txOutPowerBackoffCode >> (8U * i)) & 0xFFU);
    }
    report->chirpCount = cfg->chirpCount > 0xFFU ? 0xFFU : (uint8_t)cfg->chirpCount;
    report->chirpVaries = cfg->chirpVariation != 0U ? 1U : 0U;
    for (i = 0U; i < cfg->chirpCount && i < L3_RF_MAX_CHIRPS; i++) {
        report->chirpTxEnable[i] = cfg->chirpTxEnable[i];
        report->txUsed |= cfg->chirpTxEnable[i];
    }
    report->framePeriodUs = cfg->framePeriodicity / 200U;
    report->burstUs = (uint32_t)(((uint64_t)cfg->chirpCount * cfg->numLoops *
                                  ((uint64_t)cfg->idleTimeConst + cfg->rampEndTime)) /
                                 100ULL);
    report->offUsPer33Ms = l3_rf_off_time_us(report->burstUs, report->framePeriodUs);
}

/* Counted off-time for the window that starts at start. */
static uint32_t counted_off_us(uint64_t start, uint32_t burstUs, uint32_t periodUs)
{
    uint64_t end = start + L3_RF_OFF_WINDOW_US;
    uint64_t total = 0U;
    uint64_t k;

    for (k = start / periodUs; k * periodUs < end; k++) {
        uint64_t from = k * periodUs + burstUs;
        uint64_t to = (k + 1U) * periodUs;

        if (from < start) {
            from = start;
        }
        if (to > end) {
            to = end;
        }
        if (to > from && to - from >= L3_RF_OFF_MIN_GAP_US) {
            total += to - from;
        }
    }
    return (uint32_t)total;
}

uint32_t l3_rf_off_time_us(uint32_t burstUs, uint32_t periodUs)
{
    /* The sum is linear in the window's start between the points where an
     * edge of the window meets an edge of a pause or cuts one to exactly
     * the shortest pause that counts. The worst case is at one of those
     * points or a microsecond to either side. */
    uint64_t points[6];
    uint32_t worst = L3_RF_OFF_WINDOW_US;
    uint32_t window;
    uint32_t i;
    int32_t step;

    if (periodUs == 0U || burstUs >= periodUs ||
        periodUs - burstUs < L3_RF_OFF_MIN_GAP_US) {
        return 0U;
    }
    if (burstUs == 0U) {
        return L3_RF_OFF_WINDOW_US;
    }
    window = L3_RF_OFF_WINDOW_US % periodUs;
    points[0] = 0U;                                      /* the window starts with a burst */
    points[1] = burstUs;                                 /* ... with a pause */
    points[2] = periodUs - L3_RF_OFF_MIN_GAP_US;         /* ... cutting a pause to the minimum */
    points[3] = (uint64_t)periodUs - window;             /* the window ends with a burst */
    points[4] = (uint64_t)periodUs + burstUs - window;   /* ... with a pause */
    points[5] = (uint64_t)periodUs + burstUs + L3_RF_OFF_MIN_GAP_US - window;
    for (i = 0U; i < 6U; i++) {
        for (step = -1; step <= 1; step++) {
            /* One period up, so a step back from 0 stays positive. */
            uint64_t start = (points[i] % periodUs) + periodUs + (uint64_t)(int64_t)step;
            uint32_t counted = counted_off_us(start, burstUs, periodUs);

            if (counted < worst) {
                worst = counted;
            }
        }
    }
    return worst;
}

static uint32_t bit_count(uint8_t value)
{
    uint32_t count = 0U;

    while (value != 0U) {
        count += (uint32_t)(value & 1U);
        value >>= 1U;
    }
    return count;
}

int32_t l3_rf_check(uint8_t profile, const L3RfReport *report)
{
    uint32_t lowKhz;
    uint32_t highKhz;
    uint32_t low;
    uint32_t high;
    uint32_t i;
    int32_t backoff = -1;
    uint8_t unequal = 0U;

    if (profile == (uint8_t)L3_RF_PROFILE_OFF) {
        return L3_RF_OK;
    }
    if (profile >= (uint8_t)L3_RF_PROFILE_COUNT || report == NULL) {
        return L3_RF_ERR_PROFILE;
    }
    if (report->chirpCount == 0U || report->chirpCount > L3_RF_MAX_CHIRPS) {
        return L3_RF_ERR_NO_CHIRPS;
    }
    if (report->chirpVaries != 0U) {
        return L3_RF_ERR_CHIRP_VARIES;
    }
    lowKhz = (profile == (uint8_t)L3_RF_PROFILE_PAUSED ? L3_RF_PAUSED_LOW_MHZ
                                                        : L3_RF_WIDE_LOW_MHZ) * 1000U;
    highKhz = (profile == (uint8_t)L3_RF_PROFILE_PAUSED ? L3_RF_PAUSED_HIGH_MHZ
                                                         : L3_RF_WIDE_HIGH_MHZ) * 1000U;
    low = report->startKhz < report->endKhz ? report->startKhz : report->endKhz;
    high = report->startKhz < report->endKhz ? report->endKhz : report->startKhz;
    if (low < lowKhz) {
        return L3_RF_ERR_BAND_LOW;
    }
    if (high > highKhz) {
        return L3_RF_ERR_BAND_HIGH;
    }
    for (i = 0U; i < report->chirpCount; i++) {
        uint8_t mask = report->chirpTxEnable[i];

        if (bit_count(mask) != 1U || (mask >> L3_RF_MAX_TX) != 0U) {
            return L3_RF_ERR_TX_PER_CHIRP;
        }
    }
    for (i = 0U; i < L3_RF_MAX_TX; i++) {
        if ((report->txUsed & (uint8_t)(1U << i)) == 0U) {
            continue;
        }
        if (report->backoffDb[i] < L3_RF_MIN_BACKOFF_DB) {
            return L3_RF_ERR_BACKOFF_LOW;
        }
        if (backoff >= 0 && backoff != (int32_t)report->backoffDb[i]) {
            unequal = 1U;
        }
        backoff = (int32_t)report->backoffDb[i];
    }
    if (unequal != 0U) {
        return L3_RF_ERR_BACKOFF_UNEQUAL;
    }
    if (profile == (uint8_t)L3_RF_PROFILE_PAUSED &&
        report->offUsPer33Ms < L3_RF_PAUSED_MIN_OFF_US) {
        return L3_RF_ERR_OFF_TIME;
    }
    return L3_RF_OK;
}

const char *l3_rf_error_text(int32_t error)
{
    switch (error) {
    case L3_RF_OK:
        return "fits";
    case L3_RF_ERR_NO_CHIRPS:
        return "the cfg has no chirp, or too many";
    case L3_RF_ERR_BAND_LOW:
        return "the sweep starts below the band";
    case L3_RF_ERR_BAND_HIGH:
        return "the sweep ends above the band";
    case L3_RF_ERR_TX_PER_CHIRP:
        return "every chirp must enable exactly one TX";
    case L3_RF_ERR_BACKOFF_LOW:
        return "a TX in use has less than 3 dB of back-off";
    case L3_RF_ERR_BACKOFF_UNEQUAL:
        return "the TX in use must share one back-off";
    case L3_RF_ERR_CHIRP_VARIES:
        return "a chirp changes the profile's frequency, slope or timing";
    case L3_RF_ERR_OFF_TIME:
        return "under 16.5 ms off per 33 ms in pauses of 2 ms or more";
    default:
        return "not a profile";
    }
}

uint32_t l3_rf_bin_width_um(const L3RfCfg *cfg, uint32_t fftSize)
{
    int64_t slope;

    if (cfg == NULL || fftSize == 0U) {
        return 0U;
    }
    slope = slope_hz_per_us(cfg);
    if (slope < 0) {
        slope = -slope;
    }
    if (slope == 0) {
        return 0U;
    }
    /* c / (2 x sampled Hz) x samples / fftSize, with sampled Hz = slope x
     * samples x 1000 / rate(ksps): the samples cancel. In micrometres. */
    return (uint32_t)((SPEED_OF_LIGHT_M_S * cfg->digOutSampleRate * 500ULL) /
                      ((uint64_t)slope * fftSize));
}

uint32_t l3_rf_wavelength_nm(const L3RfReport *report)
{
    if (report == NULL || report->centreKhz == 0U) {
        return 0U;
    }
    return (uint32_t)((SPEED_OF_LIGHT_M_S * 1000000ULL) / report->centreKhz);
}

uint32_t l3_rf_format(uint8_t profile, const L3RfReport *report, char *out, uint32_t cap)
{
    char masks[4U * L3_RF_MAX_CHIRPS + 1U];
    uint32_t used = 0U;
    uint32_t i;
    int written;

    if (report == NULL || out == NULL || cap == 0U) {
        return 0U;
    }
    masks[0] = '\0';
    for (i = 0U; i < report->chirpCount && i < L3_RF_MAX_CHIRPS; i++) {
        written = snprintf(&masks[used], sizeof(masks) - used, "%s%u", i == 0U ? "" : ",",
                           (unsigned)report->chirpTxEnable[i]);
        if (written < 0 || (uint32_t)written >= sizeof(masks) - used) {
            return 0U;
        }
        used += (uint32_t)written;
    }
    written = snprintf(out, cap,
                       "profile=%s start_mhz=%u end_mhz=%u backoff_db=%u,%u,%u tx_masks=%s "
                       "frame_us=%u burst_us=%u off_us_per_33ms=%u",
                       l3_rf_name(profile), (unsigned)((report->startKhz + 500U) / 1000U),
                       (unsigned)((report->endKhz + 500U) / 1000U),
                       (unsigned)report->backoffDb[0], (unsigned)report->backoffDb[1],
                       (unsigned)report->backoffDb[2], masks[0] != '\0' ? masks : "-",
                       (unsigned)report->framePeriodUs, (unsigned)report->burstUs,
                       (unsigned)report->offUsPer33Ms);
    if (written < 0 || (uint32_t)written >= cap) {
        out[0] = '\0';
        return 0U;
    }
    return (uint32_t)written;
}
