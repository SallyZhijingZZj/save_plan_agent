"""Default repository locations for the direct-code experiment."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXPERIMENT = ROOT / "experiments" / "direct_code_l_shape"
CONFIG = ROOT / "examples" / "config.json"
