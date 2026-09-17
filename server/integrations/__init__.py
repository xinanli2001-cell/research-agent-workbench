"""Bounded integrations used by the research-agent scheduler.

The modules in this package deliberately do not own scheduling, persistence,
budget reservations, or user permissions.  They return observations for the
core service to validate and commit.
"""

__all__ = ["documents", "executor", "literature", "llm", "skills"]
