"""l3_dump.c wires the tee band, the range-only impact and the impact fit the
way firmware_replay does. The board file needs TI headers, so this reads its
source; the behaviour is tested through the replay (test_iwr6843_firmware_replay*).

Band off (bandBins 0, the default) must be exactly the board's old behaviour:
the club track reads the trigger's region, the ball is armed at the tee and
the post-impact targets are unfiltered. Band on: before impact the club track
reads the whole window, keeping only targets short of the band
(firmware_replay._pre_impact_club_targets); after impact the band is dropped
from the targets (l3_band_filter). The band is placed on the noisiest idle
bins near the destination (l3_band_place over gBandNoise) and frozen while a
club track is active."""

from __future__ import annotations

import re

from openflight.iwr6843.firmware_host import FIRMWARE_DIR

SOURCE = (FIRMWARE_DIR / "l3_dump.c").read_text(encoding="utf-8")


def body(name: str) -> str:
    """The body of the static function ``name`` (its definition, not a
    forward declaration: only the definition is followed by a brace)."""
    match = re.search(rf"static \w+ {name}\([^)]*\)\s*\{{(.*?)\n\}}", SOURCE, re.S)
    assert match, name
    return match.group(1)


def test_globals_for_the_band_the_range_impact_and_the_fit():
    for declaration in (
        "static l3_impact_fit_cfg_t gImpactFitCfg;",
        "static l3_band_t           gBand;",
        "static l3_impact_t         gRangeImpact;",
        "static l3_impact_fit_t     gImpactFit;",
        "static l3_band_noise_t     gBandNoise;",
        "static uint8_t             gBandFrozen;",
    ):
        assert declaration in SOURCE, declaration
    assert '#include "l3_band.h"' in SOURCE
    assert '#include "l3_impact_fit.h"' in SOURCE


def test_band_off_is_no_band_on_every_pre_impact_frame():
    self_trigger = body("l3_considerSelfTrigger")
    enabled = self_trigger.index("if (gImpactFitCfg.bandBins > 0.0F) {")
    off = self_trigger.index("gBand.valid = 0U;")
    assert enabled < off < self_trigger.index("l3_preImpactClubTargets(")


def test_noise_map_is_updated_only_from_idle_frames_span_by_span():
    """After the club track update: an active track freezes the band; an idle
    frame thaws it and feeds each span it scored to the noise map (l3_scan.h:
    the club's, the fallback's and the band-interior chunk)."""
    self_trigger = body("l3_considerSelfTrigger")
    track = self_trigger.index("appended = l3_track_update(&gClubTrack,")
    active = self_trigger.index("if (gClubTrack.active) {", track)
    frozen = self_trigger.index("gBandFrozen = 1U;", active)
    thawed = self_trigger.index("gBandFrozen = 0U;", frozen)
    update = self_trigger.index(
        "l3_band_noise_update_span(&gBandNoise, gTrigCfg.stat, frame.binStart,", thawed
    )
    assert "windowCount, fed[k]->first," in self_trigger[update : update + 200]
    assert track < active < frozen < thawed < update
    assert "l3_band_noise_update(&gBandNoise" not in SOURCE, "never the whole window"
    for index, span in enumerate(("club", "leave", "chunk")):
        assert f"fed[{index}] = &{span};" in self_trigger[thawed:update]
    assert "if (fed[k]->count > 0U) {" in self_trigger[thawed:update]


def test_noise_map_is_reset_once_with_the_fit_defaults():
    """The map persists across shots: reset only where the fit's defaults are
    set once, never at rearm."""
    ensure = body("l3_ensureRadarCal")
    defaults = ensure.index("l3_impact_fit_cfg_defaults(&gImpactFitCfg);")
    assert ensure.index("l3_band_noise_reset(&gBandNoise);") > defaults
    assert SOURCE.count("l3_band_noise_reset(") == 1
    assert "l3_band_noise_reset" not in body("l3_trigRearm")


def test_pre_impact_club_targets_come_from_the_club_span_short_of_a_valid_band():
    """The helper scores nothing: obs is indexed by the frame's local bin and the
    scan plan's spans were scored into it."""
    helper = body("l3_preImpactClubTargets")
    assert "l3_verticalResidual(" not in helper
    extract = helper.index("found = l3_obs_extract(params, frameIndex, frameUs, club->first,")
    assert "&obs[club->first - windowFirst], club->count," in helper[extract:]
    keep = helper.index("found = l3_band_keep_short(&gBand, targets, found);")
    clutter = helper.index(
        "return l3_band_clutter_filter(&gBandNoise, gImpactFitCfg.clutterSigmas, targets, found);"
    )
    assert extract < keep < clutter
    assert "l3_band_filter" not in helper, "before impact: short of the band, not merely outside"


def test_the_dump_carries_the_clutter_map_after_the_temperature_report():
    """Version 10 (dump_format.h, dump.py): the map follows the temperature
    report, header then means, spreads and update counts, only with one.
    Version 11 (firmware 1.0.5) keeps it and adds the fire record after it;
    version 12 (1.0.6) is the same with the record's aim tail."""
    match = re.search(r"int32_t l3_cli_dump\([^)]*\)\s*\{(.*?)\n\}", SOURCE, re.S)
    assert match, "l3_cli_dump (a CLI handler, not static)"
    dump = match.group(1)
    version = dump.index("h.version = L3_DUMP_VERSION_AIM;")
    temperature = dump.index(
        "UART_writePolling(gDataUart, (uint8_t *)&tempReport, sizeof(tempReport));"
    )
    header = dump.index("UART_writePolling(gDataUart, (uint8_t *)&clutter, sizeof(clutter));")
    avg = dump.index("(uint8_t *)gBandNoise.avg, mapBins * sizeof(float));")
    dev = dump.index("(uint8_t *)gBandNoise.dev, mapBins * sizeof(float));")
    seen = dump.index("(uint8_t *)gBandNoise.seen, mapBins);")
    assert version < temperature < header < avg < dev < seen
    assert "L3_DUMP_VERSION_CAPTURE_TEMPERATURE" not in dump


def test_club_track_reads_the_helper_and_the_trigger_keeps_its_region():
    self_trigger = body("l3_considerSelfTrigger")
    trig = self_trigger.index("l3_trig_observe(&gTrig, gPreFramesCaptured, teeBin,")
    helper = self_trigger.index(
        "found = l3_preImpactClubTargets(obs, frame.binStart, &club, &leave,"
    )
    track = self_trigger.index("appended = l3_track_update(&gClubTrack, targets, found,")
    assert trig < helper < track
    assert "l3_obs_extract(" not in self_trigger, "the club's targets come from the helper only"
    assert "l3_channelSnapshot(&frame, (uint32_t)hit->peakBin - frame.binStart," in self_trigger


def test_range_impact_runs_every_pre_impact_frame_and_feeds_the_shot():
    self_trigger = body("l3_considerSelfTrigger")
    delivery = self_trigger.index("(void)l3_track_delivery(&gClubTrack, 8U, &gDelivery);")
    club_in = self_trigger.index(
        "l3_impact_fit_track(&gImpactFitCfg, L3_FIT_CLUB_IN, l3_fit_span_point,"
    )
    ranged = self_trigger.index("ranged = l3_impact_update_range(&gRangeImpact, &clubIn, &clubNow,")
    assert delivery < club_in < ranged
    # The approach-end rule sees this frame's newest point only when one was taken.
    club_now = self_trigger.index("clubNow.ballRangeM = (float)teeBin * gClubTrack.cfg.binWidthM;")
    took = self_trigger.index("if (appended && gClubTrack.count > 0U &&", club_now)
    assert club_in < club_now < took < self_trigger.index("clubNow.appended = 1U;") < ranged
    # The range-only impact or the ball-leave fallback is the self-trigger:
    # it feeds the shot, then freezes.
    fired = self_trigger.index("fired = (ranged || left) ? 1 : 0;")
    observe_call = self_trigger.index("l3_shotObserve(placedBin, fired, impactUs);")
    assert ranged < fired < observe_call < self_trigger.index("if (!fired) {")
    observe = body("l3_shotObserve")
    assert "in.rangeFired = (uint8_t)(fired ? 1U : 0U);" in observe
    assert "in.impactTimestampUs = fired ? impactUs : frameUs;" in observe


def test_the_ball_leave_fallback_reads_its_span_before_the_club_targets_reuse_the_buffer():
    """Band on, l3_leave_targets reads the scan plan's span beyond the band into
    the club's target buffer (no new RAM), before the club's own extraction
    overwrites it, and reports the median there as the post window's floor. No
    band, no fallback."""
    targets = body("l3_preImpactClubTargets")
    guard = targets.index("if (gBand.valid && leave->count > 0U) {")
    read = targets.index(
        "uint32_t leaving = l3_leave_targets(&gLeave, params, &obs[leave->first - windowFirst],"
    )
    assert "&gLeaveFloor);" in targets[read : read + 400]
    update = targets.index("*left = l3_leave_update(&gLeave, targets, leaving, gBand.hiBin,")
    club = targets.index("found = l3_obs_extract(params, frameIndex, frameUs, club->first,")
    assert guard < read < update < club
    # Armed by the club track as it stood after the last frame, near the band,
    # as the replay's _leave_club_near asks it.
    near = targets.index("? l3_leave_club_near(&gLeave.cfg, gClubTrack.active,")
    assert read < near < update
    assert "gClubTrack.count, newest.rangeBin," in targets[near:update]
    assert "gBand.loBin)" in targets[near:update]
    assert "0.5F * (gBand.loBin + gBand.hiBin), near);" in targets[update:club]
    self_trigger = body("l3_considerSelfTrigger")
    assert "int32_t left = 0;" in self_trigger
    assert "&left);" in self_trigger[self_trigger.index("l3_preImpactClubTargets(") :]


def test_the_fire_is_dated_by_the_rule_that_fired():
    self_trigger = body("l3_considerSelfTrigger")
    assert (
        "impactUs = ranged ? gRangeImpact.impactTimestampUs : gLeave.impactTimestampUs;"
        in self_trigger
    )


def test_the_ball_leave_fallback_is_set_up_rearmed_and_logged():
    assert "static l3_leave_t          gLeave;" in SOURCE
    assert "l3_leave_rearm(&gLeave);" in body("l3_trigRearm")
    # The rule's settings live in the rule itself (#491): the defaults are
    # filled once, "trackCfg leave" changes them, and a triggerCfg keeps them.
    assert "l3_leave_cfg_defaults(&gLeave.cfg);" in body("l3_ensureRadarCal")
    assert "l3_leave_cfg_t leaveCfg = gLeave.cfg;" in SOURCE
    assert "l3_leave_cfg_defaults(&leaveCfg);" not in SOURCE
    assert "l3_units_leave(&gUnits, &leaveCfg);" in SOURCE
    assert "l3_leave_init(&gLeave, &leaveCfg);" in SOURCE
    log = body("l3_cli_triggerLog")
    track = log[log.index('strcmp(argv[1], "track") == 0') :]
    assert "(void)l3_leave_format(&gLeave, line, sizeof(line));" in track
    makefile = (FIRMWARE_DIR / "makefile").read_text(encoding="utf-8")
    assert " l3_leave.c " in makefile


def test_post_impact_targets_are_band_filtered():
    ball_track = body("l3_considerBallTrack")
    extract = ball_track.index("found = l3_obs_extract(&params, frameIndex, gPostTimestampUs,")
    band = ball_track.index("found = l3_band_filter(&gBand, targets, found);")
    follow = ball_track.index("l3_track_follow(&gClubTrack, targets, found,")
    assert extract < band < follow


def test_ball_tracker_is_armed_at_the_band_edge():
    assert "return gBand.valid ? gBand.hiBin : (float)teeBin;" in body("l3_ballArmBin")
    assert "l3_ball_track_anchor(&gBallTrack, (float)teeBin, l3_ballArmBin(teeBin)," in body(
        "l3_shotObserve"
    )


def test_impact_fit_runs_before_the_result_is_built():
    ball_track = body("l3_considerBallTrack")
    assert ball_track.index("l3_impactFitRun();") < ball_track.index("l3_result_build(")
    run = body("l3_impactFitRun")
    assert "l3_fit_span_after(&gClubTrack, gShot.impactFrame, &clubOut);" in run
    assert "l3_impact_fit_run(&gImpactFitCfg, &clubIn, &clubOut, &ballOut," in run
    assert "gShot.impactTimestampUs = l3_round_us(gImpactFit.impactUs);" in run


def test_the_impact_fit_measures_against_the_time_the_shot_froze():
    """The fit replaces the shot's impact time, and the ball search runs it a
    second time (#389): both runs measure against the frozen time, kept at
    RESULT, and a run without a verdict leaves the shot on it."""
    assert "static uint32_t gImpactFrozenUs L3_HSRAM_DIAG;" in SOURCE
    flat = " ".join(SOURCE.split())
    gate = flat.index("if (gShot.state == L3_SHOT_RESULT && !gShotResultReady) {")
    keep = flat.index("gImpactFrozenUs = gShot.impactTimestampUs;", gate)
    first = flat.index("l3_impactFitRun();", gate)
    assert gate < keep < first < flat.index("gShotResultReady = 1U;", gate)
    assert SOURCE.count("gImpactFrozenUs = gShot.impactTimestampUs;") == 1
    run = " ".join(body("l3_impactFitRun").split())
    call = run.index("(uint8_t)(gTrigDestBall ? 0U : 1U), gImpactFrozenUs, &gImpactFit);")
    reset = run.index("gShot.impactTimestampUs = gImpactFrozenUs;")
    refined = run.index("gShot.impactTimestampUs = l3_round_us(gImpactFit.impactUs);")
    assert call < reset < refined
    # RESULT, and the ball search on the track it adopts.
    assert SOURCE.count("l3_impactFitRun();") == 2
    assert body("l3_ballLineRun").count("l3_impactFitRun();") == 1


def test_rearm_forgets_the_range_impact_and_the_fit():
    rearm = body("l3_trigRearm")
    assert "l3_impact_rearm(&gRangeImpact);" in rearm
    assert "l3_impact_fit_reset(&gImpactFit);" in rearm


def test_fit_cfg_defaults_once_so_a_configured_band_persists():
    """trackCfg impactFit may come before or after triggerCfg/sensorStart:
    only the first l3_ensureRadarCal sets the defaults."""
    ensure = body("l3_ensureRadarCal")
    assert "if (!gImpactFitCfgSet) {" in ensure
    assert ensure.index("if (!gImpactFitCfgSet) {") < ensure.index(
        "l3_impact_fit_cfg_defaults(&gImpactFitCfg);"
    )
    assert SOURCE.count("l3_impact_fit_cfg_defaults(") == 1
    configure = body("l3_clubTrackConfigure")
    assert "l3_units_fit(&gUnits, &gImpactFitCfg);" in configure
    assert "l3_impactArm();" in configure
    assert "l3_impactArm();" in body("l3_cli_trackCfgImpact")


def test_band_command_is_a_track_cfg_sub_mode():
    """The CLI table is at the SDK's CLI_MAX_CMD: a sub-mode, not a new command."""
    track_cfg = body("l3_cli_trackCfg")
    assert 'strcmp(argv[1], "impactFit") == 0' in track_cfg
    assert "return l3_cli_trackCfgImpactFit(argc, argv);" in track_cfg
    handler = body("l3_cli_trackCfgImpactFit")
    assert "l3_parseFloats(argc, argv, 2, 1U, values) != 0" in handler
    assert "!(values[0] >= 0.0F)" in handler, "negative and NaN refused"
    assert "values[0] > L3_IMPACT_FIT_MAX_BAND_BINS" in handler
    assert handler.index("l3_ensureRadarCal();") < handler.index(
        "gImpactFitCfg.bandBins = values[0];"
    )
    assert 'CLI_write("Done\\n");' in handler
    assert "#define L3_IMPACT_FIT_MAX_BAND_BINS 64.0F" in SOURCE
    assert "tableEntry[19]" not in SOURCE


def test_track_log_prints_the_impact_fit_after_the_impact():
    log = body("l3_cli_triggerLog")
    assert log.index("l3_impact_format(&gRangeImpact, line, sizeof(line));") < log.index(
        "l3_impact_fit_format(&gImpactFit, line, sizeof(line));"
    )


def test_new_modules_are_in_the_board_image():
    makefile = (FIRMWARE_DIR / "makefile").read_text(encoding="utf-8")
    assert "l3_band.c" in makefile and "l3_impact_fit.c" in makefile


def test_post_impact_ball_runs_before_the_club_which_gets_the_scene():
    ball_track = body("l3_considerBallTrack")
    ball = ball_track.index("l3_ball_track_update_joint(&gBallTrack")
    club = ball_track.index("l3_track_follow(&gClubTrack")
    assert ball < club
    assert "L3_TRACK_NO_TARGET" in ball_track[ball:club]
    assert "&follow)" in ball_track[club : club + 200]
    assert "l3_track_recent_rate(&gBallTrack.core)" in ball_track
    assert "gBallTrack.lastTargetIndex" in ball_track


def test_post_impact_unknown_approach_falls_back_to_the_club_ceiling():
    ball_track = body("l3_considerBallTrack")
    assert "L3_TRACK_FOLLOW_UNKNOWN_APPROACH_MPS" in ball_track
    assert "gShot.delivery.speedValid" in ball_track


def test_board_places_the_band_from_the_noise_map_until_frozen():
    self_trigger = body("l3_considerSelfTrigger")
    place = self_trigger.index("l3_band_place(&gBandNoise,")
    targets = self_trigger.index("l3_preImpactClubTargets(")
    assert place < targets
    assert "gBandFrozen" in self_trigger[: place + 200]
    assert "l3_band_noise_update_span(&gBandNoise," in self_trigger
    assert "gBandFrozen = 0U" in body("l3_trigRearm")
    assert "l3_band_around" not in SOURCE


def test_ball_snr_is_a_track_cfg_sub_mode():
    """The ball tracker's extraction snr is set apart from the trigger's."""
    track_cfg = body("l3_cli_trackCfg")
    assert 'strcmp(argv[1], "ballSnr") == 0' in track_cfg
    assert "return l3_cli_trackCfgBallSnr(argc, argv);" in track_cfg
    handler = body("l3_cli_trackCfgBallSnr")
    assert "l3_parseFloats(argc, argv, 2, 1U, values) != 0" in handler
    # 0 restores the firmware default; otherwise at least the floor. NaN refused.
    assert "!(values[0] == 0.0F || values[0] >= 1.0F)" in handler
    assert "gBallSnr = values[0];" in handler
    assert "static float               gBallSnr;" in SOURCE


def test_ball_extraction_uses_the_configured_ball_snr_else_the_default():
    ball_track = body("l3_considerBallTrack")
    assert "params.snr = (gBallSnr > 0.0F) ? gBallSnr : gBallTrackCfg.snr;" in ball_track
    # ... lowered to the history's snr with recovery on (the replay's same call).
    lowered = "params.snr = l3_ball_track_extract_snr(&gBallTrack.cfg, params.snr);"
    assert ball_track.index(lowered) > ball_track.index("params.snr = (gBallSnr")


def test_ball_angles_take_the_ball_tracks_rate_for_the_tdm_branch():
    ball = body("l3_considerBallTrack")
    assert (
        "float rateMps = l3_track_recent_rate(&gBallTrack.core) * gBallTrack.core.cfg.binWidthM;"
        in ball
    )
    # the measured lag-1 phase stays the rotor; the fitted rate is the radial velocity
    flat = " ".join(ball.split())
    assert "if (rateMps == 0.0F) { rateMps = newest.radialVelocityMps; }" in flat
    assert "hit->dopplerPhaseRad, rated ? rateMps : 0.0F, &snapshot);" in flat
    assert "continuousTdm" not in SOURCE


def test_every_appended_ball_points_channels_are_kept_for_result():
    """As firmware_replay._replay_post_frame: the channels of every appended
    point are kept, the track's first included (it has no rate, so no estimate
    yet), and the first estimate only runs with a rate."""
    flat = " ".join(body("l3_considerBallTrack").split())
    appended = flat.index(
        "if (ballAppended && gBallTrack.lastTargetIndex < found && "
        "l3_track_point(&gBallTrack.core, gBallTrack.core.count - 1U, &newest)) {"
    )
    rated = flat.index("uint8_t rated = (uint8_t)(gBallTrack.core.count > 1U);", appended)
    keep = flat.index(
        "l3_ball_angles_keep(&gBallAngles, newest.timestampUs, newest.rangeBin, &snapshot);", rated
    )
    estimate = flat.index("if (rated && l3_angle_estimate(&gRadarCal, &snapshot, &angle)) {", keep)
    assert appended < rated < keep < estimate
    assert body("l3_considerBallTrack").count("l3_ball_angles_keep(") == 1
    # The other site is the ball search's adopted points (#389).
    assert SOURCE.count("l3_ball_angles_keep(") == 2
    assert body("l3_ballLineRun").count("l3_ball_angles_keep(") == 1


def test_the_ball_solve_settles_the_angles_before_the_direction_fit():
    """l3_ballSolve is the one place the ball is solved: the angles settled, then
    the direction fitted."""
    solve = " ".join(body("l3_ballSolve").split())
    settle = solve.index(
        "(void)l3_ball_track_settle_angles(&gBallTrack, &gBallAngles, &gRadarCal, &gLaunch, "
        "&gBallAnglesReport);"
    )
    fit = solve.index("l3_ball_track_reconstruct(&gBallTrack, &gLaunch);")
    assert settle < fit
    assert SOURCE.count("l3_ball_track_settle_angles(") == 1


def test_the_ball_solve_takes_the_speed_from_the_doppler_once_the_direction_is_fitted():
    """The speed is corrected along the fitted direction (#453), so it follows the
    fit."""
    solve = " ".join(body("l3_ballSolve").split())
    fit = solve.index("l3_ball_track_reconstruct(&gBallTrack, &gLaunch);")
    speed = solve.index(
        "(void)l3_ball_track_doppler_speed(&gBallTrack, &gBallAnglesReport, &gLaunch);"
    )
    assert fit < speed
    assert SOURCE.count("l3_ball_track_doppler_speed(") == 1


def test_result_solves_the_ball_once_and_builds_the_packet_from_it():
    flat = " ".join(SOURCE.split())
    gate = flat.index("if (gShot.state == L3_SHOT_RESULT && !gShotResultReady) {")
    solve = flat.index("l3_ballSolve();", gate)
    build = flat.index("l3_result_build(&gShot, &gBallTrack, &gLaunch,", gate)
    ready = flat.index("gShotResultReady = 1U;", gate)
    assert gate < solve < build < ready
    assert flat[gate:ready].count("l3_ballSolve();") == 1
    # Two callers: RESULT, and the ball search on the track it adopts (#389).
    assert SOURCE.count("l3_ballSolve();") == 2
    assert body("l3_ballLineRun").count("l3_ballSolve();") == 1


def test_the_kept_channels_live_in_hs_ram_and_are_cleared_with_the_ball_track():
    """DATA_RAM is full (L3_HSRAM_DIAG); HS-RAM is not zeroed at load, so the
    store is cleared wherever the ball track is initialised or rearmed."""
    assert "static l3_ball_angles_t gBallAngles L3_HSRAM_DIAG;" in SOURCE
    assert "static l3_ball_angles_report_t gBallAnglesReport L3_HSRAM_DIAG;" in SOURCE
    flat = " ".join(SOURCE.split())
    for site in (
        "l3_ball_track_reset(&gBallTrack);",
        "l3_ball_track_init(&gBallTrack, &gBallTrackCfg);",
    ):
        assert flat.count(site) == 1, site
        after = flat[flat.index(site) :][:200]
        assert "l3_ball_angles_init(&gBallAngles);" in after, site
        assert "memset(&gBallAnglesReport, 0, sizeof(gBallAnglesReport));" in after, site


def test_the_shot_status_prints_what_settling_did():
    flat = " ".join(SOURCE.split())
    launch = flat.index("(void)l3_launch_format(&gLaunch, line, sizeof(line));")
    report = flat.index(
        "(void)l3_ball_angles_format(&gBallAnglesReport, line, sizeof(line));", launch
    )
    assert report - launch < 200


def test_the_board_build_compiles_the_ball_angles_module():
    makefile = (FIRMWARE_DIR / "makefile").read_text(encoding="utf-8")
    sources = next(line for line in makefile.splitlines() if line.startswith("SOURCES"))
    assert " l3_ball_angles.c " in sources


def test_hypothesis_angles_take_their_fitted_rate_for_the_tdm_branch():
    ball = body("l3_considerBallTrack")
    hyps = ball[ball.index("l3_ball_hyp_fit(") :]
    assert "hit->dopplerPhaseRad, radial, &snapshot);" in hyps


def test_no_launch_reset_names_the_removed_late_window():
    assert "lateFrom" not in SOURCE and "L3_LAUNCH_NO_LATE" not in SOURCE


def test_track_cfg_cal_and_elem_survive_trigger_cfg_and_sensor_start():
    """Only l3_ensureRadarCal initialises gRadarCal, and only
    when it has never been set; nothing else overwrites it."""
    assert SOURCE.count("l3_cal_identity(&gRadarCal") == 1
    ensure = body("l3_ensureRadarCal")
    assert "if (gRadarCal.virtualElements == 0U) {" in ensure
    for handler in ("l3_cli_triggerCfg", "l3_cli_sensorStart"):
        assert "gRadarCal =" not in body(handler)
        assert "memset(&gRadarCal" not in body(handler)


def test_a_fallback_fire_seeds_the_ball_tracker_with_the_balls_points():
    """After the fallback's late fire the ball is too smeared for the tracker to
    acquire; the points it was confirmed on start the flight, right after the
    arm. The club's approach-end rule may fire on the same frame
    (20260809_114519): the fallback's points are the ball whichever rule dates
    impact. So are a candidate's still waiting to be seen again when the
    club's rule fires (l3_leave_seed_points, #426)."""
    self_trigger = body("l3_considerSelfTrigger")
    observe = self_trigger.index("l3_shotObserve(placedBin, fired, impactUs);")
    seed = self_trigger.index(
        "(void)l3_ball_track_seed(&gBallTrack, gLeave.point, l3_leave_seed_points(&gLeave));"
    )
    guard = self_trigger.rindex(
        "if (fired && gBallTrack.armed && l3_leave_seed_points(&gLeave) > 0U) {", 0, seed
    )
    assert observe < guard < seed < self_trigger.index("if (!fired) {")


def test_the_fallbacks_stretch_follows_a_ball_it_waits_to_see_again():
    """A candidate (#426) is confirmed on the frames after its step: by then a
    driver's ball is past the leaveBins beyond the band, so the stretch is
    re-aimed at the candidate's line, after the plan and before anything is
    scored. The bin count per frame does not change."""
    self_trigger = body("l3_considerSelfTrigger")
    plan = self_trigger.index(
        "l3_scan_pre(&gScanCfg, frame.binStart, windowCount, frame.binStart + first, count,"
    )
    expected = self_trigger.index(
        "if (l3_leave_expected(&gLeave, gPreFramesCaptured * (uint32_t)gFramePeriodUs,"
    )
    follow = self_trigger.index(
        "l3_scan_leave_follow(&gScanCfg, frame.binStart, windowCount, &gBand,"
    )
    stale = self_trigger.index("if (l3_detectFrameStale(&frame)) {")
    assert plan < expected < follow < stale


# --- the scan plan (l3_scan.h) -------------------------------------------------
#
# The board scores a bin in ~73 us and has 3 ms a frame; the detect task
# outranks the CLI and the trigger notices. Scoring the trigger region and then
# the whole window (~5.1 ms) starved them the moment the trigger was armed.


def test_globals_for_the_scan_plan():
    for declaration in (
        "static l3_scan_cfg_t       gScanCfg;",
        "static uint32_t            gMapCursor;",
        "static float               gLeaveFloor;",
        "static uint8_t             gDetectBehind;",
        "static uint32_t            gDetectShed;",
    ):
        assert declaration in SOURCE, declaration
    assert '#include "l3_scan.h"' in SOURCE
    assert "l3_scan_cfg_defaults(&gScanCfg);" in body("l3_clubTrackConfigure")
    assert "gLeaveFloor = 0.0F;" in body("l3_trigRearm")
    makefile = (FIRMWARE_DIR / "makefile").read_text(encoding="utf-8")
    assert " l3_scan.c " in makefile


def test_a_span_is_scored_once_per_frame_into_the_frames_local_bins():
    """The plan's global spans become the frame's local bins, and each bin is
    scored once through the span scorer both cores share (bit-map dedupe:
    host tested in test_iwr6843_firmware_dsp_score)."""
    score = body("l3_scoreSpans")
    assert "l3_dsp_spans_localize(frame->binStart, frame->binCount, spans, n, local);" in score
    assert "uint32_t scored[L3_DSP_BITMAP_WORDS] = { 0U, 0U };" in score
    mss = body("l3_mssScoreSpans")
    assert "l3_dsp_spans_score(local, n, frame->binCount, l3_mssScorer," in mss
    assert "l3_verticalResidual((const l3_detect_frame_t *)ctx, localBin, NULL, out);" in body(
        "l3_mssScorer"
    )


def test_the_band_is_placed_before_the_plan_and_the_trigger_reads_its_clipped_region():
    self_trigger = body("l3_considerSelfTrigger")
    place = self_trigger.index("l3_band_place(&gBandNoise,")
    plan = self_trigger.index(
        "l3_scan_pre(&gScanCfg, frame.binStart, windowCount, frame.binStart + first, count,"
    )
    stale = self_trigger.index("if (l3_detectFrameStale(&frame)) {")
    observe = self_trigger.index(
        "l3_trig_observe(&gTrig, gPreFramesCaptured, teeBin, region.first,"
    )
    helper = self_trigger.index("l3_preImpactClubTargets(obs, frame.binStart, &club, &leave,")
    assert place < plan < stale < observe < helper
    # Every scored bin is a span's; nothing scores the window.
    assert self_trigger.count("l3_verticalResidual(") == 0
    for k, span in enumerate(("region", "club", "leave", "chunk")):
        assert f"plan[{k}] = {span};" in self_trigger
    assert self_trigger.count("l3_scoreSpans(&frame, plan, 4U, obs);") == 1


def test_an_idle_frame_that_is_not_behind_refreshes_a_band_interior_chunk():
    self_trigger = body("l3_considerSelfTrigger")
    chunk = self_trigger.index("l3_scan_map_chunk(&gScanCfg, frame.binStart, windowCount, &gBand,")
    assert "if (!gClubTrack.active && !gDetectBehind) {" in self_trigger[chunk - 120 : chunk]


def test_band_off_scores_only_the_trigger_region():
    self_trigger = body("l3_considerSelfTrigger")
    off = self_trigger.index("gBand.valid = 0U;")
    region = self_trigger.index("region.first = frame.binStart + first;", off)
    assert "club = region;" in self_trigger[region : region + 200]


def test_behind_the_detect_task_sheds_the_ball_detector_and_the_map_chunk():
    """A newer frame landed before this one was taken: skip what the trigger's
    fire does not need, so the backlog drains and the CLI gets its time. The
    club's angle is no longer shed: it left the decision path (a queued
    snapshot, l3_angle_queue.h), and every point keeps it."""
    task = body("l3_detectTask")
    behind = task.index("gDetectBehind = ((uint32_t)(gPreFramesCaptured - epoch) >= 1U) ? 1U : 0U;")
    shed = task.index("if (!gDetectBehind) {", behind)
    ball = task.index("l3_considerBall(queuedSlot);", shed)
    trigger = task.index("l3_considerSelfTrigger(queuedSlot);", ball)
    assert behind < shed < ball < trigger
    assert "gDetectShed++;" in task
    self_trigger = body("l3_considerSelfTrigger")
    assert "if (!gClubTrack.active && !gDetectBehind) {" in self_trigger, "the map chunk"
    assert "gClubTrack.count > 1U && !gDetectBehind" not in self_trigger, "angles never shed"


def test_impact_freezes_the_post_floor_at_the_lower_of_the_median_and_the_swing_floor():
    """l3_scan_post_floor over the fallback's median and the trigger's floor
    from before the club came through (l3_swing_floor), as the replay does."""
    observe = body("l3_shotObserve")
    arm = observe.index("l3_ball_track_arm(&gBallTrack, &anchor,")
    freeze = observe.index("gBallFloor = l3_scan_post_floor(gLeaveFloor,", arm)
    assert "l3_swing_floor_value(&gSwingFloor, gTrig.floor));" in observe[freeze : freeze + 200]
    assert "if (gBand.valid) {" in observe[arm:freeze]


def test_the_swing_floor_follows_the_club_track_and_is_cleared_on_rearm():
    assert "static l3_swing_floor_t     gSwingFloor;" in SOURCE
    self_trigger = body("l3_considerSelfTrigger")
    update = self_trigger.index("appended = l3_track_update(&gClubTrack, targets, found,")
    swing = self_trigger.index(
        "l3_swing_floor_update(&gSwingFloor, gClubTrack.active, gTrig.floor);", update
    )
    assert swing - update < 300, "right after the club track's update"
    assert "memset(&gSwingFloor, 0, sizeof(gSwingFloor));" in SOURCE


def test_after_impact_the_ball_tracker_scores_the_post_spans_against_the_frozen_floor():
    """The ball's span and the club's (l3_scan_post), merged so no bin is
    extracted twice, each scored once and extracted after the last one's
    targets; the whole window only without a band."""
    ball_track = body("l3_considerBallTrack")
    band = ball_track.index("if (gImpactFitCfg.bandBins > 0.0F && gBand.valid) {")
    post = ball_track.index("l3_scan_post(&gScanCfg, frame.binStart, count, &gBand,")
    assert "&ballSpan, &clubSpan);" in ball_track[post : post + 400]
    merge = ball_track.index("spans = l3_scan_merge(ballSpan, clubSpan, merged);", post)
    score = ball_track.index("l3_scoreSpans(&frame, merged, spans, obs);", merge)
    extract = ball_track.index(
        "found += l3_obs_extract(&params, frameIndex, gPostTimestampUs, merged[k].first,", score
    )
    assert "&targets[found], L3_OBS_MAX_TARGETS - found);" in ball_track[extract : extract + 300]
    whole = ball_track.index("l3_obs_floor_update(&gBallFloor,", extract)
    assert band < post < merge < score < extract < whole
    # The club track's prediction, as the ball's: from its last point and rate.
    assert "gClubTrack.active && gClubTrack.count > 0U" in ball_track[band:post]


def test_result_reconstructs_the_ball_once_before_building_the_result():
    flat = " ".join(SOURCE.split())
    gate = flat.index("if (gShot.state == L3_SHOT_RESULT && !gShotResultReady) {")
    # The reconstruction is in the ball solve (l3_ballSolve).
    fit = flat.index("l3_ballSolve();", gate)
    build = flat.index("l3_result_build(&gShot, &gBallTrack, &gLaunch,", gate)
    assert gate < fit < build
    assert "l3_ball_track_reconstruct(&gBallTrack, &gLaunch);" in body("l3_ballSolve")


def test_the_ball_reconstruction_is_profiled():
    assert SOURCE.count("l3_profileStage(L3_PROF_RECONSTRUCT,") == 1


def test_the_per_frame_paths_do_not_reconstruct():
    """The ball's reconstruction has one call site, the ball solve, which the
    per-frame path only reaches at RESULT; the board never reconstructs the
    club and its frozen delivery is the unfiltered one."""
    assert SOURCE.count("l3_ball_track_reconstruct(") == 1
    assert "l3_ball_track_reconstruct(" in body("l3_ballSolve")
    per_frame = " ".join(body("l3_considerBallTrack").split())
    gate = per_frame.index("if (gShot.state == L3_SHOT_RESULT && !gShotResultReady) {")
    assert per_frame.count("l3_ballSolve();") == 1
    assert per_frame.index("l3_ballSolve();") > gate
    assert "l3_track_kf_run(" not in SOURCE
    assert "l3_track_delivery_filtered(" not in SOURCE


def test_per_frame_launch_stops_once_the_result_is_ready():
    # l3_ball_track_launch resets gLaunch, wiping the angles RESULT reconstructed.
    ball_track = body("l3_considerBallTrack")
    assert re.search(
        r"if \(!gShotResultReady\) \{\s*\(void\)l3_ball_track_launch\(&gBallTrack, &gLaunch\);\s*\}",
        ball_track,
    )
    assert ball_track.index("l3_ball_track_launch(") < ball_track.index("l3_ballSolve();")


# --- the range window (l3_window.h, "captureCfg window") ------------------------


def test_the_window_ram_is_loaded_after_the_hwa_reset_and_before_the_paramsets():
    reset = SOURCE.index("errCode = HWA_reset(gHwaHandle);")
    load = SOURCE.index("errCode = HWA_configRam(gHwaHandle, HWA_RAM_TYPE_WINDOW_RAM,")
    ping = SOURCE.index("errCode = l3_configHwaProcessParam(L3_HWA_PARAM_FFT_PING,")
    pong = SOURCE.index("errCode = l3_configHwaProcessParam(L3_HWA_PARAM_FFT_PONG,")
    assert reset < load < ping < pong
    between = SOURCE[reset:load]
    assert "if (gRangeWindow == L3_RANGE_WINDOW_HANN) {" in between
    assert "l3_window_hann_q17(gRangeWindowCoeffs, N_SAMPLES);" in between
    assert "coeffs * (uint32_t)sizeof(int32_t), 0U);" in SOURCE[load : load + 200]


def test_the_live_paramsets_window_only_when_asked():
    process = body("l3_configHwaProcessParam")
    assert "fftMode.windowEn = (gRangeWindow != L3_RANGE_WINDOW_NONE)" in process
    assert "fftMode.winSymm = (gRangeWindow != L3_RANGE_WINDOW_NONE)" in process
    assert "? HWA_FFT_WINDOW_SYMMETRIC" in process
    assert "fftMode.windowStart = 0U;" in process
    assert "static uint8_t             gRangeWindow = L3_RANGE_WINDOW_NONE;" in SOURCE


def test_captureCfg_window_sets_it_while_stopped():
    window = body("l3_cli_captureCfgWindow")
    assert window.index("if (gCaptureActive) {") < window.index("gRangeWindow = window;")
    assert "l3_window_parse(argv[2], &window) != 0" in window
    dispatch = body("l3_cli_captureCfg")
    assert 'strcmp(argv[1], "window") == 0' in dispatch


def test_the_dump_says_which_window_it_was_recorded_with():
    match = re.search(r"int32_t l3_cli_dump\([^)]*\)\s*\{(.*?)\n\}", SOURCE, re.S)
    dump = match.group(1)
    assert "clutter.rangeWindow = gRangeWindow;" in dump
    assert dump.index("clutter.rangeWindow = gRangeWindow;") < dump.index(
        "UART_writePolling(gDataUart, (uint8_t *)&clutter, sizeof(clutter));"
    )


def test_the_clubs_claim_reaches_the_ball_history_after_the_club_follow():
    """The ball is updated before the club is followed, so its own call can
    only pass L3_TRACK_NO_TARGET: the club's claimed target is noted on the
    ball's history right after the follow (l3_ball_track_note_club), with the
    same frame number and the club's lastTargetIndex, as the replay does."""
    ball_track = body("l3_considerBallTrack")
    ball = ball_track.index("l3_ball_track_update_joint(&gBallTrack")
    club = ball_track.index("l3_track_follow(&gClubTrack")
    note = ball_track.index("l3_ball_track_note_club(&gBallTrack, frameIndex,")
    assert ball < club < note
    assert "gClubTrack.lastTargetIndex" in ball_track[note : note + 120]
    between = ball_track[club:note]
    assert "l3_ball_track_update_joint" not in between and between.count(";") == 1


def test_ball_fit_heights_are_a_track_cfg_sub_mode():
    """firmware 1.0.5: the board's ball fit takes the measured antenna and ball
    heights instead of its 0.152 m / 0.04 m defaults."""
    track_cfg = body("l3_cli_trackCfg")
    assert 'strcmp(argv[1], "fitGeom") == 0' in track_cfg
    assert "return l3_cli_trackCfgFitGeom(argc, argv);" in track_cfg
    handler = body("l3_cli_trackCfgFitGeom")
    assert "l3_parseFloats(argc, argv, 2, 2U, values) != 0" in handler
    # 0 keeps a value's default; otherwise inside the limits. NaN refused.
    assert "!(values[i] == 0.0F ||" in handler
    assert "gFitRadarHeightM = values[0];" in handler
    assert "gFitTeeBallHeightM = values[1];" in handler
    assert "static float               gFitRadarHeightM;" in SOURCE
    assert "static float               gFitTeeBallHeightM;" in SOURCE


def test_the_ball_fit_heights_survive_the_ball_track_reset():
    """The ball track config is reset to its defaults on every triggerCfg: the
    kept heights go on top of the reset and before the track copies it."""
    reset = SOURCE.index("l3_ball_track_cfg_defaults(&gBallTrackCfg);")
    init = SOURCE.index("l3_ball_track_init(&gBallTrack, &gBallTrackCfg);", reset)
    between = SOURCE[reset:init]
    assert "gBallTrackCfg.fit.radarHeightM = gFitRadarHeightM;" in between
    assert "gBallTrackCfg.fit.teeBallHeightM = gFitTeeBallHeightM;" in between


def test_the_firmware_height_limits_are_the_tunables_bounds():
    from openflight.iwr6843 import tunables

    low = float(re.search(r"#define L3_FIT_GEOM_MIN_M ([0-9.]+)F", SOURCE).group(1))
    high = float(re.search(r"#define L3_FIT_GEOM_MAX_M ([0-9.]+)F", SOURCE).group(1))
    for name in ("ball.fit.radarHeightM", "ball.fit.teeBallHeightM"):
        tunable = tunables.BY_NAME[name]
        assert (tunable.low, tunable.high) == (low, high), name


# --- the fire record (#387, firmware 1.0.5) -----------------------------------------


def _dump_body() -> str:
    match = re.search(r"int32_t l3_cli_dump\([^)]*\)\s*\{(.*?)\n\}", SOURCE, re.S)
    assert match
    return match.group(1)


def test_the_fire_record_is_taken_when_the_self_trigger_fires():
    """Inside if (fired): after the notice and the delivery, before the shot
    machine moves on, from the state that fired."""
    self_trigger = body("l3_considerSelfTrigger")
    fired = self_trigger.index("if (fired) {")
    delivery = self_trigger.index("(void)l3_track_delivery(&gClubTrack, 8U, &gDelivery);", fired)
    take = self_trigger.index("l3_fire_record_take(&gFireRecord,", fired)
    shot = self_trigger.index("l3_shotObserve(placedBin, fired, impactUs);", fired)
    assert delivery < take < shot
    call = self_trigger[take : self_trigger.index(";", take)]
    assert "ranged ? L3_FIRE_SOURCE_RANGE : L3_FIRE_SOURCE_LEAVE" in call
    for argument in (
        "gPreFramesCaptured",
        "teeBin",
        "&gTrig",
        "&gClubTrack",
        "&gRangeImpact",
        "&gLeave",
        "&gBand",
    ):
        assert argument in call, argument


def test_the_fire_record_lives_in_hs_ram_and_is_cleared_at_start_and_rearm():
    assert "static l3_fire_record_t   gFireRecord L3_HSRAM_DIAG;" in SOURCE
    assert "l3_fire_record_clear(&gFireRecord);" in body("l3_trigRearm")
    init = SOURCE.index("memset(&gTiming, 0, sizeof(gTiming));")
    assert "l3_fire_record_clear(&gFireRecord);" in SOURCE[init : init + 300]


def test_the_dump_carries_the_fire_record_after_the_clutter_map():
    """Version 11: the record follows the map's update counts, always (valid=0
    when the board did not fire, as on a GPIO edge)."""
    dump = _dump_body()
    seen = dump.index("(uint8_t *)gBandNoise.seen, mapBins);")
    record = dump.index(
        "UART_writePolling(gDataUart, (uint8_t *)&gFireRecord, sizeof(gFireRecord));"
    )
    descriptors = dump.index("l3_writeFrameDescriptor(")
    assert seen < record < descriptors


def test_the_dump_format_names_versions_11_and_12_as_the_host_does():
    from openflight.iwr6843 import dump

    header = (FIRMWARE_DIR / "dump_format.h").read_text(encoding="utf-8")
    fire = int(re.search(r"#define L3_DUMP_VERSION_FIRE (\d+)", header).group(1))
    aim = int(re.search(r"#define L3_DUMP_VERSION_AIM\s+(\d+)", header).group(1))
    assert fire == dump.DUMP_VERSION_FIRE == 11
    assert aim == dump.DUMP_VERSION_AIM == dump.MAX_SUPPORTED_DUMP_VERSION == 12


def test_triggerlog_fire_prints_the_record_and_its_points():
    trigger_log = body("l3_cli_triggerLog")
    branch = trigger_log.index('strcmp(argv[1], "fire") == 0')
    end = trigger_log.index('CLI_write("Done\\n");', branch)
    fire = trigger_log[branch:end]
    assert "l3_fire_record_format(&gFireRecord, line, sizeof(line));" in fire
    assert "l3_fire_record_format_point(&gFireRecord, index, line, sizeof(line)) > 0" in fire
    assert "trace|track|shot|fire|" in SOURCE


def test_the_fire_module_is_built_on_the_board_and_the_host():
    from openflight.iwr6843 import firmware_host

    makefile = (FIRMWARE_DIR / "makefile").read_text(encoding="utf-8")
    assert " l3_fire.c" in makefile
    assert "l3_fire.c" in firmware_host.HOST_SOURCES
    assert '#include "l3_fire.h"' in SOURCE


# --- the follow lead and the aim in the fire record (#386, firmware 1.0.6) -----------------


def test_the_destination_is_the_firmware_function_with_the_ball_cfg_lead():
    self_trigger = body("l3_considerSelfTrigger")
    call = self_trigger.index("l3_trig_destination(gTrigCfg.teeBin, gBallCfg.follow, locked,")
    assert "gBallCfg.followLeadBins, &gTrigDest);" in self_trigger[call : call + 200]
    assert "teeBin = gTrigDest.bin;" in self_trigger
    assert "placedBin = locked ? ballBin : teeBin;" in self_trigger
    # The fallback is still counted, now from the destination's source.
    assert "if (gTrigDest.source == L3_TRIG_DEST_FALLBACK) {" in self_trigger


def test_the_trigger_aims_short_of_the_ball_but_the_ball_stays_where_it_is():
    """teeBin (the aim) drives the detector region, the trace and the
    crossing and end rules; placedBin (the ball) the band, the ball position,
    the impact fit's origin and the shot's ball track. Equal at lead 0."""
    self_trigger = body("l3_considerSelfTrigger")
    for aimed in (
        "l3_trig_region(&gTrigCfg, teeBin,",
        "l3_trig_observe(&gTrig, gPreFramesCaptured, teeBin,",
        "gClubTrack.count, (float)teeBin * gClubTrack.cfg.binWidthM,",
        "clubNow.ballRangeM = (float)teeBin * gClubTrack.cfg.binWidthM;",
    ):
        assert aimed in self_trigger, aimed
    for placed in (
        "l3_band_place(&gBandNoise, (float)placedBin,",
        "gClubTrackDest = placedBin;",
        "l3_frames_observe(&gRadarCal, (float)placedBin * gClubTrack.cfg.binWidthM,",
        "l3_shotObserve(placedBin, fired, impactUs);",
    ):
        assert placed in self_trigger, placed
    assert "l3_band_place(&gBandNoise, (float)teeBin" not in self_trigger
    assert "(float)teeBin * gClubTrack.cfg.binWidthM, 0.0F, 0.0F" not in self_trigger


def test_the_notice_time_and_the_aim_go_into_the_fire_record():
    self_trigger = body("l3_considerSelfTrigger")
    fired = self_trigger.index("if (fired) {")
    notice = self_trigger.index('l3_queueNoticeLine("Triggered\\n", 1U);', fired)
    stamp = self_trigger.index("noticeUs = (gDetectEvent.acquired != 0U)", fired)
    take = self_trigger.index("l3_fire_record_take(&gFireRecord,", fired)
    aim = self_trigger.index("l3_fire_record_set_aim(&gFireRecord, &gTrigDest, noticeUs);", fired)
    assert notice < stamp < take < aim
    assert "l3_cyclesToUs(Cycleprofiler_getTimeStamp() - gDetectEvent.acquired)" in self_trigger
    assert ": L3_FIRE_NO_TIME;" in self_trigger[stamp : stamp + 200]


def test_ball_cfg_takes_the_follow_lead_and_a_dash_keeps_a_default():
    ball = body("l3_cli_ball")
    assert 'argc >= 4 && argc <= 8 && strcmp(argv[1], "cfg") == 0' in ball
    for index in (4, 5, 6, 7):
        assert f'if (argc > {index} && strcmp(argv[{index}], "-") != 0) {{' in ball, index
    lead = ball.index("value = strtoul(argv[7], &end, 10);")
    check = ball[lead : lead + 400]
    assert "value > L3_TRIG_FOLLOW_LEAD_MAX" in check
    assert "cfg.followLeadBins = (uint8_t)value;" in check
    assert "followLeadBins]" in ball  # the usage line names it


def test_triggerlog_fire_prints_the_aim_line_and_stats_the_destination():
    log = body("l3_cli_triggerLog")
    fire = log.index('strcmp(argv[1], "fire") == 0')
    aim = log.index("l3_fire_record_format_aim(&gFireRecord, line, sizeof(line)) > 0", fire)
    points = log.index("l3_fire_record_format_point(&gFireRecord", fire)
    assert aim < points
    assert "trig dest=%u source=%s locked=%u lead=%u fallback=%u" in SOURCE
    assert "trig dest=%u source=%s locked=- lead=%u fallback=%u" in SOURCE


def test_the_dump_writes_version_12_with_the_whole_record():
    dump = _dump_body()
    assert "h.version = L3_DUMP_VERSION_AIM;" in dump
    assert "UART_writePolling(gDataUart, (uint8_t *)&gFireRecord, sizeof(gFireRecord));" in dump


# --- the radio profile (l3_rf_limits.h, "captureCfg rf") ------------------------


def test_the_radio_profile_is_off_until_a_session_asks():
    assert "static uint8_t             gRfProfile = L3_RF_PROFILE_OFF;" in SOURCE


def test_captureCfg_rf_sets_it_while_stopped():
    rf = body("l3_cli_captureCfgRf")
    assert rf.index("if (gCaptureActive) {") < rf.index("gRfProfile = profile;")
    assert "l3_rf_parse(argv[2], &profile) != 0" in rf
    dispatch = body("l3_cli_captureCfg")
    assert 'strcmp(argv[1], "rf") == 0' in dispatch
    # Only the CLI sets it: a stop, a restart or a flushCfg leaves it alone.
    assert len(re.findall(r"gRfProfile\s*=[^=]", SOURCE)) == 2


def test_sensorStart_checks_the_profile_before_the_front_end_is_configured():
    start = body("l3_cli_sensorStart")
    read = start.index("MMWave_getProfileCfg(gCtrlCfg.u.frameCfg.profileHandle[0],")
    check = start.index("rfError = l3_rf_check(gRfProfile, &gRfReport);")
    refuse = start.index('CLI_write("Error: the cfg does not fit radio profile %s: %s\\n",')
    plan = start.index("l3_finalizeCapturePlan(")
    config = start.index("MMWave_config(gMMWaveHandle, &gCtrlCfg, &errCode)")
    assert read < check < refuse < plan < config
    assert "return -1;" in start[refuse : refuse + 200]


def test_sensorStart_refuses_and_never_corrects():
    """The host sets the values: nothing on the board writes the profile's fields."""
    writes = re.findall(r"(\S+)txOutPowerBackoffCode\s*=[^=]", SOURCE)
    assert writes == ["rf->"], "only the copy the check reads"


def test_the_check_reads_every_frame_chirps_tx_mask():
    read = body("l3_rfReadCfg")
    assert "MMWave_getNumChirps(gCtrlCfg.u.frameCfg.profileHandle[0], &numChirps, &errCode)" in read
    assert "for (index = 1U; index <= numChirps; index++) {" in read, "the SDK counts from 1"
    assert "rf->chirpTxEnable[slot] = (uint8_t)chirp.txEnable;" in read
    assert "chirp.startFreqVar != 0U" in read and "chirp.idleTimeVar != 0U" in read


def test_the_rules_follow_the_sweeps_units():
    """l3_units.h: distances, speeds and durations follow the running sweep."""
    configure = body("l3_clubTrackConfigure")
    for call in (
        "l3_unitsConfigure();",
        "l3_units_track(&gUnits, &cfg);",
        "l3_units_fit(&gUnits, &gImpactFitCfg);",
        "l3_units_leave(&gUnits, &leaveCfg);",
        "l3_units_scan(&gUnits, &gScanCfg);",
        "l3_units_ball(&gUnits, &gBallTrackCfg);",
        "l3_impactArm();",
    ):
        assert call in configure, call
    # Each conversion runs on a cfg fresh from its defaults.
    assert configure.index("l3_track_cfg_defaults(&cfg);") < configure.index("l3_units_track(")
    assert configure.index("l3_scan_cfg_defaults(&gScanCfg);") < configure.index("l3_units_scan(")
    assert configure.index("l3_ball_track_cfg_defaults(&gBallTrackCfg);") < configure.index(
        "l3_units_ball("
    )
    assert "2.0F * gUnits.wavelengthM / (4.0F * gTrigLoopPeriodS)" in configure
    # The wavelength is no longer a constant anywhere on the board's trigger path.
    assert "L3_OBS_WAVELENGTH_M" not in SOURCE
    assert "params.loopPeriodS = gTrigLoopPeriodS;" not in SOURCE
    assert SOURCE.count("l3_units_doppler_period(&gUnits, gTrigLoopPeriodS)") == 3

    trigger = body("l3_cli_triggerCfg")
    assert trigger.index("l3_units_trig(&gUnits, &cfg);") < trigger.index("strtoul(argv[1]")

    units = body("l3_unitsConfigure")
    assert "(gTrackRangeResM > 0.0) ? (float)gTrackRangeResM : gCfgBinWidthM" in units
    assert "l3_units_set(&gUnits, binWidthM, gCfgWavelengthM, (uint32_t)gFramePeriodUs);" in units

    start = body("l3_cli_sensorStart")
    assert "gCfgBinWidthM = (float)l3_rf_bin_width_um(&rf, N_SAMPLES) * 1.0e-6F;" in start
    assert "gCfgWavelengthM = (float)l3_rf_wavelength_nm(&gRfReport) * 1.0e-9F;" in start
    assert "l3_units_reference(&gUnits);" in body("l3_initTask")


def test_trackcfg_refuses_a_range_step_that_is_not_the_cfgs():
    track = body("l3_cli_trackCfg")
    assert "!l3_units_same_step((float)values[1], gCfgBinWidthM)" in track
    assert "Error: trackCfg range step %u um is not the cfg's %u um" in track
    assert track.index("l3_units_same_step(") < track.index("gTrackRangeResM = values[1];")


def test_the_default_club_points_follow_the_frame_period():
    arm = body("l3_impactArm")
    assert "if (!gImpactMinPointsNamed) {" in arm
    assert "cfg.minPoints = l3_units_points(&gUnits, cfg.minPoints);" in arm
    assert "l3_impact_init(&gRangeImpact, &gImpactCfg);" not in SOURCE
    impact = body("l3_cli_trackCfgImpact")
    assert impact.count("gImpactMinPointsNamed = 1U;") == 2
    assert impact.count("gImpactMinPointsNamed = 0U;") == 1


def test_stats_rf_prints_the_line():
    stats = body("l3_cli_stats")
    assert 'if (argc == 2 && strcmp(argv[1], "rf") == 0) {' in stats
    line = body("l3_statsRf")
    assert "l3_rf_format(gRfProfile, &gRfReport, line, (uint32_t)sizeof(line))" in line
    # DATA_RAM is full: the report and its line live in the spare shared RAM, which boot clears.
    assert "static char line[200] L3_HSRAM_DIAG;" in line
    assert "static L3RfReport          gRfReport L3_HSRAM_DIAG;" in SOURCE
    assert "memset(&gRfReport, 0, sizeof(gRfReport));" in body("l3_initTask")


def test_paused_runs_without_the_periodic_calibration():
    """A calibration transmission in a pause would break the off-time sum."""
    start = body("l3_startFrontEnd")
    assert "(gRfProfile != L3_RF_PROFILE_PAUSED);" in start
    assert "enableCalibration    = true;" in start


def test_the_board_makefile_builds_the_module():
    makefile = (FIRMWARE_DIR / "makefile").read_text(encoding="utf-8")
    assert " l3_rf_limits.c " in makefile
