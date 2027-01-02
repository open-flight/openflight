/* IWR6843 radio profiles: what the accepted cfg will transmit, and the check
 * that refuses a cfg outside the profile the host asked for.
 *
 * "captureCfg rf <off|wide|paused>" names a profile; sensorStart then
 * refuses to start unless the cfg fits it. The board refuses and never
 * corrects: the host sets the values (docs/iwr6843/index.md). "off" is the
 * power-up default and checks nothing, so hosts and cfgs older than 1.2.0
 * keep working.
 *
 * Every number here comes from the cfg. Nothing is measured: a cfg that
 * passes is configured for the profile's limits, no more.
 *
 * Inputs are the SDK's own codes (mmwavelink rlProfileCfg_t, rlChirpCfg_t,
 * rlFrameCfg_t) so the conversions are tested on the host too. Pure C, no
 * hardware.
 */
#ifndef L3_RF_LIMITS_H
#define L3_RF_LIMITS_H

#include <stdint.h>

enum {
    L3_RF_PROFILE_OFF = 0,    /* no check: the power-up default */
    L3_RF_PROFILE_WIDE = 1,   /* 57-64 GHz at 100 mW e.i.r.p. and 10 dBm */
    L3_RF_PROFILE_PAUSED = 2, /* 57-61.56 GHz with 16.5 ms off in any 33 ms */
    L3_RF_PROFILE_COUNT
};

/* --- the limits ------------------------------------------------------------
 * config/radio_regions.toml carries the same numbers for the host; a test
 * fails when the two differ. */
#define L3_RF_WIDE_LOW_MHZ         57000U
#define L3_RF_WIDE_HIGH_MHZ        64000U
#define L3_RF_PAUSED_LOW_MHZ       57000U
/* The rule's edge is 61 560 MHz; the profile stops 60 MHz short of it. */
#define L3_RF_PAUSED_HIGH_MHZ      61500U
/* The chip's typical 12 dBm needs 3 dB of back-off to sit under 10 dBm. */
#define L3_RF_MIN_BACKOFF_DB       3U
/* Off-time rule: inside any 33 ms, the pauses of 2 ms or more add up to at
 * least 16.5 ms. */
#define L3_RF_OFF_WINDOW_US        33000U
#define L3_RF_OFF_MIN_GAP_US       2000U
#define L3_RF_PAUSED_MIN_OFF_US    16500U

#define L3_RF_MAX_TX               3U
#define L3_RF_MAX_CHIRPS           8U

/* --- the SDK's units for a 60 GHz device -----------------------------------
 * startFreqConst: 1 LSB = 2.7e9 / 2^26 Hz. freqSlopeConst: 1 LSB =
 * 2.7e6 * 900 / 2^26 kHz/us. idleTimeConst, adcStartTimeConst and
 * rampEndTime: 10 ns. framePeriodicity: 5 ns. digOutSampleRate: ksps. */
#define L3_RF_FREQ_SCALE_KHZ       2700000U
#define L3_RF_SLOPE_SCALE_KHZ_US   2430000000ULL
#define L3_RF_CODE_SHIFT           26U

enum {
    L3_RF_OK = 0,
    L3_RF_ERR_NO_CHIRPS = 1,       /* no chirp, or more than L3_RF_MAX_CHIRPS */
    L3_RF_ERR_BAND_LOW = 2,        /* the sweep starts below the band */
    L3_RF_ERR_BAND_HIGH = 3,       /* the sweep ends above the band */
    L3_RF_ERR_TX_PER_CHIRP = 4,    /* a chirp enables no TX, or more than one */
    L3_RF_ERR_BACKOFF_LOW = 5,     /* a used TX has less than the back-off */
    L3_RF_ERR_BACKOFF_UNEQUAL = 6, /* the used TX do not share one back-off */
    L3_RF_ERR_OFF_TIME = 7,        /* too little counted off-time per 33 ms */
    L3_RF_ERR_PROFILE = 8,         /* not a profile */
    L3_RF_ERR_CHIRP_VARIES = 9     /* a chirp shifts the profile's sweep or timing */
};

/* The accepted cfg, in the SDK's codes. */
typedef struct {
    uint32_t startFreqConst;
    int32_t  freqSlopeConst;
    uint32_t idleTimeConst;
    uint32_t adcStartTimeConst;
    uint32_t rampEndTime;
    uint32_t txOutPowerBackoffCode; /* one byte per TX, 1 dB a step */
    uint32_t numAdcSamples;
    uint32_t digOutSampleRate;
    uint32_t framePeriodicity;
    uint32_t numLoops;
    uint32_t chirpCount;
    uint8_t  chirpTxEnable[L3_RF_MAX_CHIRPS]; /* rlChirpCfg_t txEnable, per chirp */
    /* Non-zero when a chirp of the frame uses another profile or sets
     * startFreqVar, freqSlopeVar, idleTimeVar or adcStartTimeVar: the
     * numbers above would then not describe it. */
    uint32_t chirpVariation;
} L3RfCfg;

/* What that cfg transmits, in plain units. */
typedef struct {
    uint32_t startKhz;       /* where the ramp starts */
    uint32_t endKhz;         /* where it ends: start + slope x rampEndTime */
    uint32_t sampledKhz;     /* the part the ADC samples: slope x samples / rate */
    uint32_t centreKhz;      /* the middle of the sampled part */
    uint8_t  backoffDb[L3_RF_MAX_TX];
    uint8_t  txUsed;         /* bit i: TX i is enabled in some chirp */
    uint8_t  chirpCount;
    uint8_t  chirpVaries;    /* a chirp departs from the profile */
    uint8_t  chirpTxEnable[L3_RF_MAX_CHIRPS];
    uint32_t framePeriodUs;
    uint32_t burstUs;        /* first chirp to the end of the last */
    uint32_t offUsPer33Ms;   /* l3_rf_off_time_us of the two above */
} L3RfReport;

/* "off", "wide" or "paused" -> *profile; 0 on success, -1 (and *profile
 * untouched) otherwise. */
int32_t l3_rf_parse(const char *text, uint8_t *profile);
/* The name l3_rf_parse reads, "?" for an unknown profile. */
const char *l3_rf_name(uint8_t profile);

/* Fill *report from *cfg. Chirps past L3_RF_MAX_CHIRPS are not copied; the
 * count is kept so l3_rf_check refuses them. */
void l3_rf_describe(const L3RfCfg *cfg, L3RfReport *report);

/* Counted off-time in the worst 33 ms for a transmitter that is on for
 * burstUs at the start of every periodUs: over every position of the
 * window, the off stretches inside it that are each L3_RF_OFF_MIN_GAP_US or
 * longer. A pause the window cuts counts only if the part inside is still
 * that long. Exact to the microsecond. */
uint32_t l3_rf_off_time_us(uint32_t burstUs, uint32_t periodUs);

/* L3_RF_OK when *report fits profile, else the first row that fails.
 * L3_RF_PROFILE_OFF always fits. */
int32_t l3_rf_check(uint8_t profile, const L3RfReport *report);
/* One line for the CLI error, naming the row l3_rf_check refused on. */
const char *l3_rf_error_text(int32_t error);

/* Range bin width in micrometres for an fftSize-point range FFT: c / (2 x
 * the sampled sweep width) x samples / fftSize. 0 when the cfg has no sweep. */
uint32_t l3_rf_bin_width_um(const L3RfCfg *cfg, uint32_t fftSize);
/* Wavelength in nanometres at the centre of the sampled part of the sweep. */
uint32_t l3_rf_wavelength_nm(const L3RfReport *report);

/* The "stats rf" line, without a newline, into out[cap]. Returns its length,
 * 0 when it does not fit. */
uint32_t l3_rf_format(uint8_t profile, const L3RfReport *report, char *out, uint32_t cap);

#endif /* L3_RF_LIMITS_H */
