"""Hermes plugin entry point for verdict.

Hermes imports this file as part of the ``verdict`` plugin package, so the
relative import below resolves there. When the repo is used directly (tests
insert the repo root into ``sys.path``) this module can be imported as a
top-level ``__init__`` with no parent package, so the import is guarded.
"""
try:
    from .verdict.plugin import register  # noqa: F401
except ImportError:  # imported without a parent package (e.g. by pytest)
    register = None  # type: ignore[assignment]
