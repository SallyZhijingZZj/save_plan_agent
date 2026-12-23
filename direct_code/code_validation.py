"""Source validation only; floorplan design rules belong to the reviewer."""

from .errors import GeneratedCodeError


def validate_source(source: str) -> None:
    if not source.strip():
        raise GeneratedCodeError("The builder returned empty source")
    try:
        compile(source, "generated.py", "exec")
    except SyntaxError as error:
        raise GeneratedCodeError(f"Syntax validation failed: {error}") from error
