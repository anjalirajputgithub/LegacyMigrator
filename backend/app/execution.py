"""Optional job controls shared by the synchronous migration stages."""

from contextlib import contextmanager
from contextvars import ContextVar


class ExecutionStopped(BaseException):
    """Stop the pipeline without converting cancellation to a migration finding."""


_control = ContextVar("migration_execution_control", default=None)


@contextmanager
def controlled(control):
    token = _control.set(control)
    try:
        yield
    finally:
        _control.reset(token)


def current_control():
    return _control.get()


def checkpoint(stage=None, **detail):
    control = current_control()
    if control is not None:
        control.check()
        if stage is not None:
            control.event(stage, detail)
