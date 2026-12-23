import json
from pathlib import Path

from pydantic import Field

from floorplan_agent.domain.models import StrictModel


class Settings(StrictModel):
    model: str
    evaluator_model: str | None = None
    max_attempts: int = Field(default=3, ge=1, le=20)
    tolerance_m: float = Field(default=0.001, gt=0)
    timeout_seconds: float = Field(default=180, gt=0)
    mcp_command: str = "uvx"
    mcp_args: list[str] = Field(default_factory=lambda: ["blender-mcp"])
    mcp_env: dict[str, str] = Field(default_factory=lambda: {"DISABLE_TELEMETRY": "true"})

    @classmethod
    def load(cls, path: Path):
        return cls.model_validate(json.loads(path.read_text(encoding="utf-8")))
