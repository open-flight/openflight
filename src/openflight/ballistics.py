"""
Physics-based golf ball flight simulator.

Integrates the drag + Magnus ODE using RK4 to produce a deterministic
trajectory from launch conditions. When measured spin is low-confidence
or missing, `resolve_launch` substitutes a club-typical spin value so the
output remains committable (no probabilistic range).

Coordinate system (world frame):
    x — downrange, target direction
    y — lateral, +right
    z — height, up

Aerodynamic model: Cd and Cl are functions of the spin parameter
Sp = r*omega / v. Fits are consistent with Bearman & Harvey (1976) and
Kensrud & Smith (2018) measurements for dimpled golf balls in the
post-drag-crisis regime (Re ~ 5e4 to 2e5). Spin decay follows
Kiratidis & Leinweber (2018) at ~4%/s.
"""

import math
from dataclasses import dataclass
from typing import Literal, Optional

from .clubs import ClubType
from .clubs.physics import CLUB_PHYSICS
from .launch_monitor import SPIN_CONFIDENCE_HIGH, Shot

MPH_TO_MPS = 0.44704
MPS_TO_MPH = 1.0 / MPH_TO_MPS
M_TO_YD = 1.09361

# USGA maximum-conforming ball (45.93 g, 42.7 mm diameter).
# Using the max — not an average — so carry estimates are upper-bounded by
# the rules rather than by a guess at the specific ball in play.
BALL_MASS_KG = 0.04593
BALL_RADIUS_M = 0.02135
BALL_AREA_M2 = math.pi * BALL_RADIUS_M**2
AIR_DENSITY_STD = 1.225  # kg/m³ at sea level, 15 °C ISA

# Cd = CD_POLY[0] + CD_POLY[1]*Sp + CD_POLY[2]*Sp^2
# Cl = CL_POLY[0] + CL_POLY[1]*Sp + CL_POLY[2]*Sp^2, clamped at >= 0
#   Second-order polynomials in the spin parameter Sp = r*omega/v, the form
#   Ferguson, McNally & McPhee (2022, ISEA 14, doi:10.5703/1288284317493)
#   fitted to N=1040 shots (GCQuad launch conditions, FlightScope X3
#   carry/apex/offline, Pro V1, Sp 0.02-0.75). The coefficients below are
#   their published values, not re-fitted here.
#   Lift peaks near Sp ~ 0.52 and turns over, as in Bearman & Harvey (1976)
#   and Lyu, Kensrud & Smith (2018). The previous Hill-type saturating form
#   was monotonic by construction, so no choice of its two constants could
#   represent that peak, and it sat ~4 yd low on apex across every club.
#   Beyond Sp = SP_FIT_MAX both curves are held at their end value rather
#   than extrapolating a parabola into a region the fit never saw.
#
# Validation, TrackMan measured launch conditions in, simulated flight out,
# Hill form (as re-fit in #229) -> this form:
#   committed 24-shot capture:            carry RMSE 3.97 -> 2.90 yd
#   independent 5-session 279-shot set:   carry RMSE 3.48 -> 1.98 yd,
#                                         apex RMSE 4.41 -> 0.97 yd
CD_POLY = (0.1304, 0.9287, -0.8259)
CL_POLY = (0.0504, 1.2031, -1.1490)
SP_FIT_MAX = 0.75

# Exponential spin decay: ω(t) = ω₀·exp(-rate·t).
# ~4%/s per Kiratidis & Leinweber (2018); small but matters over ~6 s flights.
SPIN_DECAY_RATE = 0.04

GRAVITY = 9.81
# 500 Hz integration. RK4 error is O(dt⁵) so this is effectively exact for
# the timescales involved; larger dt starts to visibly shorten long drives.
DT_SECONDS = 0.002
# Safety cap — real shots terminate in 5–9 s; anything longer implies the
# solver went unstable or physical inputs are pathological.
MAX_FLIGHT_SECONDS = 15.0
# Trajectory sample cadence for the returned point list. Integration still
# runs at DT_SECONDS; this only controls how many points the caller sees,
# keeping payload size reasonable for UI/log consumers.
SAMPLE_INTERVAL_S = 0.05

# ISA (International Standard Atmosphere) tropospheric constants for air
# density at altitude. Valid from sea level to ~11 km (36,089 ft), which
# covers all realistic golf venues (highest course ≈ 4,300 m / 14,000 ft).
_ISA_SEA_LEVEL_TEMP_K = 288.15  # 15 °C
_ISA_LAPSE_RATE = 0.0065  # K/m
_ISA_SEA_LEVEL_PRESSURE_PA = 101325.0
_ISA_PRESSURE_EXPONENT = 5.25588  # g / (R·L) = 9.80665 / (287.058 · 0.0065)
_ISA_GAS_CONSTANT_DRY = 287.058  # J / (kg·K)
_GAS_CONSTANT_WATER_VAPOUR = 461.495  # J / (kg·K)
# Top of the troposphere. Above ~44.3 km the lapse-rate formula's temperature
# turns negative and the pressure power law returns a complex number.
MAX_ALTITUDE_M = 11_000.0

# Limits for measured weather: the coldest and hottest air recorded at the
# surface, and pressures from above the highest course to a strong high.
_WEATHER_TEMPERATURE_RANGE_C = (-90.0, 60.0)
_WEATHER_PRESSURE_RANGE_HPA = (300.0, 1100.0)


def air_density_at_altitude(altitude_m: float) -> float:
    """Return ISA dry-air density (kg/m³) at the given altitude in metres.

    Uses the standard tropospheric lapse rate (valid to ~11 km / 36,000 ft),
    which covers every realistic golf venue on Earth. The highest active
    course is around 4,300 m (14,000 ft); at that altitude air density is
    ~63% of sea level, adding roughly 10-12% to carry compared with a
    sea-level calculation.

    Args:
        altitude_m: Altitude above sea level in metres. Negative values
            (below sea level, e.g. Dead Sea) are clamped to 0, and values
            above ``MAX_ALTITUDE_M`` to that limit.

    Returns:
        Air density in kg/m³.
    """
    h = min(max(0.0, float(altitude_m)), MAX_ALTITUDE_M)
    temp_k = _ISA_SEA_LEVEL_TEMP_K - _ISA_LAPSE_RATE * h
    pressure_pa = (
        _ISA_SEA_LEVEL_PRESSURE_PA * (temp_k / _ISA_SEA_LEVEL_TEMP_K) ** _ISA_PRESSURE_EXPONENT
    )
    return pressure_pa / (_ISA_GAS_CONSTANT_DRY * temp_k)


def air_density_from_weather(
    temperature_c: float, pressure_hpa: float, relative_humidity_pct: float = 0.0
) -> float:
    """Return moist-air density (kg/m³) from measured conditions at the site.

    Args:
        temperature_c: Air temperature in °C.
        pressure_hpa: Pressure at the site in hPa, not reduced to sea level.
        relative_humidity_pct: Relative humidity, clamped to 0-100 %.

    Raises:
        ValueError: If temperature or pressure is outside what occurs at the
            Earth's surface, so a bad reading never reaches the simulator.
    """
    low_c, high_c = _WEATHER_TEMPERATURE_RANGE_C
    low_hpa, high_hpa = _WEATHER_PRESSURE_RANGE_HPA
    if not low_c <= temperature_c <= high_c:
        raise ValueError(f"temperature {temperature_c!r} °C is outside {low_c} to {high_c}")
    if not low_hpa <= pressure_hpa <= high_hpa:
        raise ValueError(f"pressure {pressure_hpa!r} hPa is outside {low_hpa} to {high_hpa}")
    humidity = min(max(0.0, float(relative_humidity_pct)), 100.0) / 100.0
    temp_k = temperature_c + 273.15
    # Magnus formula for saturation vapour pressure over water, in Pa
    # (coefficients from Alduchov & Eskridge 1996).
    saturation_pa = 610.94 * math.exp(17.625 * temperature_c / (temperature_c + 243.04))
    vapour_pa = humidity * saturation_pa
    dry_pa = pressure_hpa * 100.0 - vapour_pa
    return dry_pa / (_ISA_GAS_CONSTANT_DRY * temp_k) + vapour_pa / (
        _GAS_CONSTANT_WATER_VAPOUR * temp_k
    )


# Club-typical spin (RPM) from TrackMan PGA Tour averages.
# Used as fallback when measured spin is missing or low-confidence.
CLUB_TYPICAL_SPIN_RPM: dict[ClubType, float] = {
    club: physics.typical_spin_rpm for club, physics in CLUB_PHYSICS.items()
}


@dataclass
class LaunchConditions:
    """Deterministic launch parameters for the physics model or simulator export."""

    ball_speed_mph: float
    launch_angle_v: float
    launch_angle_h: float
    spin_rpm: float
    spin_axis_deg: float
    spin_source: Literal["measured", "club_typical"]


@dataclass
class TrajectoryPoint:
    t: float
    x: float
    y: float
    z: float
    speed_mph: float
    spin_rpm: float


@dataclass
class Trajectory:
    points: list[TrajectoryPoint]
    carry_yards: float
    apex_yards: float
    lateral_yards: float
    flight_time_s: float
    landing_speed_mph: float
    landing_angle_deg: float

    @property
    def total_yards(self) -> float:
        """Carry plus a simple rollout estimate (flatter landings roll farther)."""
        # Rough heuristic, not a physical model: a flat landing (~20°) adds
        # ~28 yd, a steep wedge landing (~60°) adds ~15 yd. Surface firmness,
        # wetness, and slope are ignored — fine for a display hint, not for
        # course-play distance.
        rollout = max(0.0, 30.0 * math.cos(math.radians(self.landing_angle_deg)))
        return self.carry_yards + rollout


def resolve_launch(shot: Shot) -> Optional[LaunchConditions]:
    """
    Produce committed launch conditions from a shot.

    Returns None if the vertical launch angle is unavailable (no physics
    simulation possible without it). Spin is taken from the measurement only
    when confidence >= SPIN_CONFIDENCE_HIGH; otherwise a club-typical value
    is substituted and `spin_source` is set to "club_typical".
    """
    if shot.launch_angle_vertical is None:
        return None

    use_measured = (
        shot.spin_rpm is not None
        and shot.spin_confidence is not None
        and shot.spin_confidence >= SPIN_CONFIDENCE_HIGH
    )
    if use_measured:
        spin_rpm = float(shot.spin_rpm)
        source: Literal["measured", "club_typical"] = "measured"
    else:
        spin_rpm = CLUB_TYPICAL_SPIN_RPM.get(shot.club, CLUB_TYPICAL_SPIN_RPM[ClubType.UNKNOWN])
        source = "club_typical"

    return LaunchConditions(
        ball_speed_mph=shot.ball_speed_mph,
        launch_angle_v=shot.launch_angle_vertical,
        launch_angle_h=shot.launch_angle_horizontal or 0.0,
        spin_rpm=spin_rpm,
        spin_axis_deg=shot.spin_axis_deg or 0.0,
        spin_source=source,
    )


def _poly(coeffs: tuple, sp: float) -> float:
    return coeffs[0] + coeffs[1] * sp + coeffs[2] * sp * sp


def _cd(sp: float) -> float:
    return _poly(CD_POLY, min(sp, SP_FIT_MAX))


def _cl(sp: float) -> float:
    if sp <= 0:
        return 0.0
    return max(0.0, _poly(CL_POLY, min(sp, SP_FIT_MAX)))


def _derivatives(
    state: tuple,
    omega: float,
    axis: tuple,
    air_density: float,
) -> tuple:
    """d/dt of (x, y, z, vx, vy, vz) under gravity + drag + Magnus."""
    _, _, _, vx, vy, vz = state
    v = math.sqrt(vx * vx + vy * vy + vz * vz)
    # At v ≈ 0 both drag and Magnus vanish (F ∝ v²) and division below
    # would be unsafe. Should only happen at the instantaneous apex of a
    # pathological straight-up launch.
    if v < 1e-6:
        return (vx, vy, vz, 0.0, 0.0, -GRAVITY)

    # Spin parameter Sp drives both Cd and Cl. Note ω is tracked separately
    # (not in the state tuple) because its decay is exponential, not an ODE
    # we want to couple into RK4.
    sp = BALL_RADIUS_M * omega / v
    cd = _cd(sp)
    cl = _cl(sp)

    # q: dynamic-pressure × reference-area / mass = acceleration per unit C.
    # Pre-dividing by mass here lets us return accelerations directly.
    q = 0.5 * air_density * v * v * BALL_AREA_M2 / BALL_MASS_KG
    drag_a = cd * q
    lift_a = cl * q

    # Drag opposes velocity: -v̂ · |F_drag|.
    ax = -drag_a * vx / v
    ay = -drag_a * vy / v
    az = -drag_a * vz / v

    # Magnus direction is (ω̂ × v̂). We compute axis × velocity and normalize
    # by the cross-product magnitude rather than |ω|·|v|·sin(θ), which avoids
    # an extra sin() and gracefully degrades when axis ∥ v (spin does no work).
    ox, oy, oz = axis
    cx = oy * vz - oz * vy
    cy = oz * vx - ox * vz
    cz = ox * vy - oy * vx
    c_mag = math.sqrt(cx * cx + cy * cy + cz * cz)
    if c_mag > 1e-6:
        ax += lift_a * cx / c_mag
        ay += lift_a * cy / c_mag
        az += lift_a * cz / c_mag

    az -= GRAVITY

    return (vx, vy, vz, ax, ay, az)


def _rk4_step(
    state: tuple,
    omega: float,
    axis: tuple,
    air_density: float,
    dt: float,
) -> tuple:
    # Unrolled per component (no generator expressions); same operation order
    # as the tuple(...) form so results are bit-identical.
    half = 0.5 * dt
    x, y, z, vx, vy, vz = state
    k1 = _derivatives(state, omega, axis, air_density)
    s2 = (
        x + half * k1[0],
        y + half * k1[1],
        z + half * k1[2],
        vx + half * k1[3],
        vy + half * k1[4],
        vz + half * k1[5],
    )
    k2 = _derivatives(s2, omega, axis, air_density)
    s3 = (
        x + half * k2[0],
        y + half * k2[1],
        z + half * k2[2],
        vx + half * k2[3],
        vy + half * k2[4],
        vz + half * k2[5],
    )
    k3 = _derivatives(s3, omega, axis, air_density)
    s4 = (
        x + dt * k3[0],
        y + dt * k3[1],
        z + dt * k3[2],
        vx + dt * k3[3],
        vy + dt * k3[4],
        vz + dt * k3[5],
    )
    k4 = _derivatives(s4, omega, axis, air_density)
    w = dt / 6.0
    return (
        x + w * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0]),
        y + w * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1]),
        z + w * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2]),
        vx + w * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3]),
        vy + w * (k1[4] + 2 * k2[4] + 2 * k3[4] + k4[4]),
        vz + w * (k1[5] + 2 * k2[5] + 2 * k3[5] + k4[5]),
    )


def simulate(
    conditions: LaunchConditions,
    air_density: float = AIR_DENSITY_STD,
    dt: float = DT_SECONDS,
    altitude_m: Optional[float] = None,
) -> Trajectory:
    """
    Integrate flight from launch to first ground contact (z = 0).
    """
    if altitude_m is not None:
        air_density = air_density_at_altitude(altitude_m)
    v0 = conditions.ball_speed_mph * MPH_TO_MPS
    la_v = math.radians(conditions.launch_angle_v)
    la_h = math.radians(conditions.launch_angle_h)

    # Initial velocity in world frame (x downrange, y right, z up).
    vx = v0 * math.cos(la_v) * math.cos(la_h)
    vy = v0 * math.cos(la_v) * math.sin(la_h)
    vz = v0 * math.sin(la_v)

    # Spin axis convention:
    #   spin_axis_deg = 0  → pure backspin, axis = -y
    #     (ω × v with v ≈ +x gives Magnus = +z, i.e. lift up — correct)
    #   spin_axis_deg > 0  → top of axis tilts toward +y (right);
    #     Magnus gains a +y component → fade/slice.
    #   spin_axis_deg < 0  → draw/hook.
    # World-frame (not velocity-frame) definition, matching launch-monitor
    # and simulator conventions where spin axis is specified at launch.
    axis_rad = math.radians(conditions.spin_axis_deg)
    axis = (0.0, -math.cos(axis_rad), math.sin(axis_rad))

    # rpm → rad/s. Decays exponentially each step; see loop below.
    omega = conditions.spin_rpm * 2 * math.pi / 60.0

    points: list[TrajectoryPoint] = [
        TrajectoryPoint(0.0, 0.0, 0.0, 0.0, conditions.ball_speed_mph, conditions.spin_rpm)
    ]

    state = (0.0, 0.0, 0.0, vx, vy, vz)
    t = 0.0
    max_z = 0.0
    last_sample_t = 0.0

    while t < MAX_FLIGHT_SECONDS:
        new_state = _rk4_step(state, omega, axis, air_density, dt)
        t += dt
        omega *= math.exp(-SPIN_DECAY_RATE * dt)

        _, _, z, _, _, _ = new_state
        if z > max_z:
            max_z = z

        # Ground contact. Linear interpolation between prev and new state
        # is sufficient because dt (2 ms) is tiny relative to the timescale
        # of the descent — the state is effectively linear across one step
        # even though the full trajectory is not.
        if z <= 0.0 and t > dt:
            prev_z = state[2]
            denom = prev_z - z
            frac = prev_z / denom if abs(denom) > 1e-9 else 0.0
            t_hit = (t - dt) + frac * dt
            final = tuple(state[i] + frac * (new_state[i] - state[i]) for i in range(6))
            fx, fy, fz, fvx, fvy, fvz = final
            v_final = math.sqrt(fvx * fvx + fvy * fvy + fvz * fvz)
            landing_angle = math.degrees(math.atan2(-fvz, math.sqrt(fvx * fvx + fvy * fvy)))
            points.append(
                TrajectoryPoint(
                    t_hit,
                    fx * M_TO_YD,
                    fy * M_TO_YD,
                    max(fz, 0.0) * M_TO_YD,
                    v_final * MPS_TO_MPH,
                    omega * 60 / (2 * math.pi),
                )
            )
            return Trajectory(
                points=points,
                carry_yards=fx * M_TO_YD,
                apex_yards=max_z * M_TO_YD,
                lateral_yards=fy * M_TO_YD,
                flight_time_s=t_hit,
                landing_speed_mph=v_final * MPS_TO_MPH,
                landing_angle_deg=landing_angle,
            )

        state = new_state

        if t - last_sample_t >= SAMPLE_INTERVAL_S:
            sx_, sy_, sz_, svx, svy, svz = state
            v = math.sqrt(svx * svx + svy * svy + svz * svz)
            points.append(
                TrajectoryPoint(
                    t,
                    sx_ * M_TO_YD,
                    sy_ * M_TO_YD,
                    sz_ * M_TO_YD,
                    v * MPS_TO_MPH,
                    omega * 60 / (2 * math.pi),
                )
            )
            last_sample_t = t

    # Flight did not terminate — return current state as best-effort
    fx, fy, fz, fvx, fvy, fvz = state
    v_final = math.sqrt(fvx * fvx + fvy * fvy + fvz * fvz)
    landing_angle = math.degrees(math.atan2(-fvz, math.sqrt(fvx * fvx + fvy * fvy)))
    return Trajectory(
        points=points,
        carry_yards=fx * M_TO_YD,
        apex_yards=max_z * M_TO_YD,
        lateral_yards=fy * M_TO_YD,
        flight_time_s=t,
        landing_speed_mph=v_final * MPS_TO_MPH,
        landing_angle_deg=landing_angle,
    )
