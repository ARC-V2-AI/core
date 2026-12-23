"""ARC Code's replacement terminal frontend.

The terminal frontend is intentionally a thin presentation/interaction layer.
Agent execution, tools, memory, notes, sessions and context management belong
to the Inference Client SDK and the bridge in :mod:`arc.code.terminal.bridge`.
"""

__all__ = ["run_app"]
