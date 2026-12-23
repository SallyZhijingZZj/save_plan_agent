"""Errors that may safely trigger another source-generation attempt."""


class GeneratedCodeError(RuntimeError):
    """Returned source is incomplete, invalid, or raised inside Blender."""
