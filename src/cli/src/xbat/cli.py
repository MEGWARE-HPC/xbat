"""XBAT CLI application and command registration."""

from .app import app

# Import command modules to register their commands with the Typer app.
from .commands import (
    auth,
    benchmarks,
    gui,
    jobs,
    measurements,
    plotting,
    roofline,
)

__all__ = [
    "app",
    "auth",
    "benchmarks",
    "gui",
    "jobs",
    "measurements",
    "plotting",
    "roofline",
]
