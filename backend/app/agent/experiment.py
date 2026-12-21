"""Internal benchmark controls. HTTP requests never populate this context."""
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class Experiment:
    static_context: bool = True
    critique: bool = True
    counterexample_repair: bool = True


experiment: ContextVar[Experiment | None] = ContextVar("migration_experiment", default=None)
