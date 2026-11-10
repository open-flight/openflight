"""Optional kiosk extensions: the one registration point for add-ons to the kiosk server.

An extension subclasses ``KioskExtension``, overrides the hooks it needs and calls
``register``; installed packages declare one under the ``openflight.kiosk_extensions``
entry-point group. Hooks run in registration order.
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import logging
import threading
from typing import Any, Callable, ContextManager, Iterator, NamedTuple, Optional

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "openflight.kiosk_extensions"


class CarryOutcome(NamedTuple):
    """What a flight model did with a shot's carry.

    ``source`` None means there is no carry: nothing stands in for it on any install
    (owner decision 1, 25 Oct 2026).
    """

    source: Optional[str]


class KioskExtension:  # pylint: disable=unused-argument
    """Base class for kiosk extensions: every hook does nothing."""

    name = "extension"

    def add_arguments(self, parser) -> None:
        """Add this extension's command-line flags to the kiosk's parser."""

    def configure(self, args, parser) -> None:
        """Validate and apply the parsed flags; call ``parser.error`` to refuse them."""

    def on_startup(self, args) -> None:
        """After session logging starts and before any sensor is opened."""

    def normal_native_sources(self):
        """Trusted archive roots for an explicitly selected normal native run."""
        return None

    def after_camera_setup(self) -> None:
        """After the high-speed camera was set up (or skipped), before any shot."""

    def before_monitor_start(self) -> None:
        """Before the OPS monitor's capture thread starts and the GATE is armed."""

    def on_shutdown(self) -> None:
        """During hardware cleanup at exit."""

    def before_capture_stop(self) -> None:
        """Quiesce a shared acquisition owner before free-play services close."""

    def after_capture_stop(self) -> None:
        """Finalize capture evidence before free play closes its log and packages."""

    def diagnostic_camera(self) -> bool:
        """True when a study page drives the camera and may exceed the armed profile."""
        return False

    def camera_runtime_class(self, base: type) -> Optional[type]:
        """A subclass of ``base`` (the camera runtime class) the kiosk runs instead, or None."""
        return None

    def trigger_evidence_provider(self) -> Optional[Callable[[float], dict]]:
        """A readiness reader the camera stamps on each trigger, or None."""
        return None

    def shot_ball_finder(self) -> Optional[Callable[..., Optional[dict]]]:
        """A finder for a shot's resting ball in its own clip's resting frames, or None.

        It is called as ``finder(frames, controls, timeout_s=...)`` and answers a dict with
        ``status`` and ``reason``; only ``status == "selected"`` with a ``ball``
        (``x``, ``y``, ``diameter_px`` in the clip's pixels) replaces the live look.
        """
        return None

    def iwr_optional(self) -> Optional[str]:
        """Why the run may continue without a failed IWR6843, or None to exit."""
        return None

    def iwr_capture_monitor_factory(self):
        """A tester-owned IWR acquisition adapter, or None for normal GPIO capture."""
        return None

    def native_internal_fusion(self):
        """True for an explicitly configured tester acquisition owner, otherwise None."""
        return None

    def session_start_config(self, config: dict) -> None:
        """Add this extension's keys to the configuration recorded at session start."""

    def ready_light_states(self, states):
        """Return the ready light's sensor states adjusted for this extension (None: off)."""
        return states

    def setup_ready_causes(self, snapshot: dict) -> list:
        """Extra ready-light causes from the setup snapshot: ("red" or "amber", what it says)."""
        return []

    def before_setup_action(self, section: str, action: str, payload: dict) -> Optional[str]:
        """A reason to refuse this setup action (e.g. a run is in progress), or None."""
        return None

    def after_setup_action(self, section: str, action: str, result: dict) -> None:
        """A setup action finished and was applied."""

    def on_shot_detected(self, shot) -> None:
        """An OPS shot reached the kiosk, before any extension may refuse it."""

    def admit_shot(self, shot) -> bool:
        """False to refuse an OPS shot before it is numbered (the extension reports why)."""
        return True

    def on_shot_accepted(self, shot) -> None:
        """A shot was numbered and will be published."""

    def extend_shot_record(self, shot, record: dict) -> None:
        """Add this extension's keys to a shot's record (``Shot.to_dict``), from its extras."""

    def check_camera_capture(self, shot, camera_capture, session_uuid: str) -> None:
        """Raise ValueError when this camera clip must not be fused into the shot."""

    def on_camera_capture(self, shot, camera_capture) -> None:
        """A camera clip matched this shot (before it is logged)."""

    def on_club_delivery(self, shot, delivery) -> None:
        """The camera's club delivery for this shot (a result, or a dict with its status)."""

    def after_enrichment(self, shot) -> None:
        """The shot's radar and camera enrichment is done (face, loft, spin axis go here)."""

    def after_speed_contract(self, shot) -> None:
        """The radial speeds are fixed; a model may add the full speeds."""

    def simulate_carry(self, shot, *, enabled: bool) -> Optional["CarryOutcome"]:
        """Simulate the flight and commit the carry, or None without a flight model.

        ``enabled`` False is ``--no-ballistics``.
        """
        return None

    def on_capture_completed(self, shot, *, background_work_complete: bool) -> None:
        """A native candidate reached a terminal outcome; pending worker ownership is explicit."""

    def after_shot_published(self, shot, *, update_kind: str) -> None:
        """A finalized shot went out ("first" or "late_update"); must not block the kiosk."""

    def observe_shot_emit(
        self, shot, event: str, payload: dict, *, final: bool, update_kind: str
    ) -> Optional[ContextManager]:
        """A context manager entered around one shot emit, or None."""
        return None

    def on_fusion_diagnostic(  # pylint: disable=too-many-arguments
        self,
        diagnostic_logger,
        session_uuid: Optional[str],
        shot,
        *,
        revision: int,
        phase: str,
        outcome: str,
        reason: Optional[str] = None,
    ) -> None:
        """One fusion lifecycle step of a shot (pending, terminal)."""


_lock = threading.Lock()
_extensions: list[KioskExtension] = []


def register(extension: KioskExtension) -> KioskExtension:
    """Add an extension once; registering it again changes nothing."""
    with _lock:
        if extension not in _extensions:
            _extensions.append(extension)
    return extension


def unregister(extension: KioskExtension) -> None:
    """Remove an extension (tests, or an extension that turns itself off)."""
    with _lock:
        if extension in _extensions:
            _extensions.remove(extension)


def registered() -> tuple[KioskExtension, ...]:
    with _lock:
        return tuple(_extensions)


def load_installed() -> list[str]:
    """Import every declared extension, logging and skipping failures; return their names."""
    loaded = []
    for entry_point in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
        try:
            extension = entry_point.load()
        except Exception:  # pylint: disable=broad-exception-caught
            logger.error("[EXTENSIONS] %s failed to load", entry_point.value, exc_info=True)
            continue
        if isinstance(extension, KioskExtension):
            register(extension)
        loaded.append(entry_point.name)
    return loaded


def _skipped(extension: KioskExtension, hook: str, error: Exception) -> None:
    logger.error(
        "[EXTENSIONS] %s.%s failed: %s: %s",
        getattr(extension, "name", type(extension).__name__),
        hook,
        type(error).__name__,
        error,
        exc_info=(type(error), error, error.__traceback__),
    )


def call_all(hook: str, *args: Any, **kwargs: Any) -> None:
    """Call one hook on every extension, in order.

    One extension raising never stops the others; the first error is raised once
    every extension has run, so the caller's stage still records it (and a
    ``check_camera_capture`` refusal still refuses).
    """
    errors: list[Exception] = []
    for extension in registered():
        try:
            getattr(extension, hook)(*args, **kwargs)
        except Exception as error:  # pylint: disable=broad-exception-caught
            _skipped(extension, hook, error)
            errors.append(error)
    if errors:
        raise errors[0]


def any_true(hook: str, *args: Any, **kwargs: Any) -> bool:
    return any(getattr(extension, hook)(*args, **kwargs) for extension in registered())


def first(hook: str, *args: Any, **kwargs: Any) -> Any:
    """The first answer that is not None, or None.

    A raising extension is skipped for a later one's answer; with no answer at all
    its error is raised, so a failure never passes for "no extension answers".
    """
    errors: list[Exception] = []
    for extension in registered():
        try:
            answer = getattr(extension, hook)(*args, **kwargs)
        except Exception as error:  # pylint: disable=broad-exception-caught
            _skipped(extension, hook, error)
            errors.append(error)
            continue
        if answer is not None:
            return answer
    if errors:
        raise errors[0]
    return None


def all_admit(shot) -> bool:
    """False as soon as one extension refuses the shot (later ones are not asked)."""
    return all(extension.admit_shot(shot) for extension in registered())


def adjust_ready_light(states):
    """The ready light's states after every extension adjusted them."""
    for extension in registered():
        if states is None:
            break
        states = extension.ready_light_states(states)
    return states


def setup_ready_causes(snapshot: dict) -> list:
    """Every extension's extra ready-light causes, in registration order."""
    causes: list = []
    for extension in registered():
        causes.extend(extension.setup_ready_causes(snapshot) or ())
    return causes


@contextlib.contextmanager
def observing_shot_emit(
    shot, event: str, payload: dict, *, final: bool, update_kind: str
) -> Iterator[None]:
    """Enter every extension's emit observer around one shot emit."""
    with contextlib.ExitStack() as stack:
        for extension in registered():
            observer = extension.observe_shot_emit(
                shot, event, payload, final=final, update_kind=update_kind
            )
            if observer is not None:
                stack.enter_context(observer)
        yield
