__all__ = ["HypercornBackend", "is_hypercorn_available"]

from typing import Any

hypercorn: Any = None
trustme: Any = None
try:
    import hypercorn
except ModuleNotFoundError:
    hypercorn = None
try:
    import trustme
except ModuleNotFoundError:
    trustme = None


def is_hypercorn_available() -> bool:
    """
    Returns True if hypercorn and trustme are available, False otherwise.
    """
    return trustme is not None and hypercorn is not None


_HypercornBackend: Any

if is_hypercorn_available():
    from .hypercorn_backend import HypercornBackend as _HypercornBackend
else:

    class _StubHypercornBackend:
        def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ARG002
            raise RuntimeError(
                "Hypercorn backend is not available. Please install hypercorn and trustme to use this backend."
            )

    _HypercornBackend = _StubHypercornBackend

HypercornBackend: Any = _HypercornBackend
