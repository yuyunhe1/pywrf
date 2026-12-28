"""Cooperative deadlines and cancellation for background route searches."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from math import ceil
from threading import Event
from time import monotonic


class PlanningCancelled(Exception):
    pass


class PlanningTimedOut(Exception):
    pass


class PlanningFinished(Exception):
    """The page finished its display and requested the accepted incumbent."""
    pass


class PlanningStageExpired(Exception):
    pass


@dataclass
class SpecifiedSchedule:
    """One monotonic schedule shared by the initial search, validation and UI."""
    started: float
    deadline: float  # Preparation ceiling until weather is ready.
    deep_search_at: float | None = None
    deep_seconds: float = 60.

    def calibrate(self, estimate, now, parent_deadline):
        if self.deep_search_at is None:
            # Normal allowance includes 10 s for loading. A cold decode may
            # take longer; it must never spend the minute reserved for search.
            self.deep_search_at = min(parent_deadline, max(self.started + 10., now) + ceil(estimate))
            self.deadline = min(parent_deadline, self.deep_search_at + self.deep_seconds)
        return dict(estimated_budget_seconds=self.deep_search_at - self.started,
                    deep_search_seconds=self.deadline - self.deep_search_at,
                    first_solution_budget_seconds=self.deadline - self.started)


@dataclass(frozen=True)
class PlanningControl:
    deadline: float
    cancel: Event
    stage_deadline: float | None = None
    progress: object = None
    finish: Event | None = None
    first_solution_deadline: float | None = None
    specified_schedule: SpecifiedSchedule | None = None


_control = ContextVar("route_planning_control", default=None)


def current_control():
    return _control.get()


def checkpoint() -> None:
    control = _control.get()
    if control is None:
        return
    if control.cancel.is_set():
        raise PlanningCancelled()
    if control.finish is not None and control.finish.is_set():
        raise PlanningFinished()
    now = monotonic()
    if now >= control.deadline:
        raise PlanningTimedOut()
    if control.stage_deadline is not None and now >= control.stage_deadline:
        raise PlanningStageExpired()


def remaining_seconds(default=600.0):
    control = _control.get()
    return max(0.0, control.deadline - monotonic()) if control else default


@contextmanager
def planning_scope(deadline: float, cancel: Event, progress=None, finish=None, first_solution_deadline=None,
                   specified_schedule=None):
    parent = current_control()
    token = _control.set(PlanningControl(deadline, cancel, progress=progress, first_solution_deadline=first_solution_deadline,
        specified_schedule=specified_schedule,
        finish=finish if finish is not None else parent.finish if parent else None))
    try:
        checkpoint()
        yield
        checkpoint()
    finally:
        _control.reset(token)


@contextmanager
def stage_budget(seconds: float):
    control = _control.get()
    token = None
    if control is not None:
        token = _control.set(replace(control, stage_deadline=monotonic() + seconds))
    try:
        checkpoint()
        yield
        checkpoint()
    finally:
        if token is not None:
            _control.reset(token)


def search_progress(value):
    control = _control.get()
    if control is not None and control.progress is not None:
        control.progress(value)
