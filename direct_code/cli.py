"""Command-line entry point for the direct-code workflow."""

import argparse
import asyncio
from pathlib import Path

from .workflow import run


def main():
    parser = argparse.ArgumentParser(
        description="Generate Blender Python and repair execution errors"
    )
    parser.add_argument(
        "--description",
        type=Path,
        help="Input prompt text file (default: experiment brief.txt)",
    )
    parser.add_argument(
        "--use-generated",
        action="store_true",
        help="Start from the existing experiment generated.py",
    )
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=3,
        help="Total attempts including the first (default: 3)",
    )
    parser.add_argument(
        "--reviewer-rules",
        type=Path,
        help="Python-review settings JSON; never included in builder input",
    )
    parser.add_argument(
        "--builder-prompt", type=Path,
        help="Complete builder instructions including code template; overrides the default or archived prompt",
    )
    parser.add_argument(
        "--from-attempt",
        type=Path,
        help="Revise a saved attempt; preserve its brief, builder prompt and rules",
    )
    parser.add_argument(
        "--boundary-image",
        type=Path,
        help="Boundary image attached to every builder request (default: description's .boundary.png)",
    )
    parser.add_argument(
        "--reference-boundary",
        type=Path,
        help="Required polygon JSON used in builder input and boundary review, then drawn after review (default: description's .boundary.json)",
    )
    parser.add_argument("--layout-image", type=Path, action="append", help="Layout reference sent on every attempt; repeat for Reference 1, 2, 3, etc. in order (default: description's .layout.png)")
    parser.add_argument(
        "--feedback",
        type=Path,
        help="Custom feedback for the first revision; requires --from-attempt",
    )
    args = parser.parse_args()
    if args.max_attempts < 1:
        parser.error("--max-attempts must be positive")
    raise SystemExit(
        asyncio.run(
            run(
                args.use_generated,
                args.max_attempts,
                args.reviewer_rules,
                args.description,
                args.from_attempt,
                args.feedback,
                args.reference_boundary,
                args.boundary_image,
                args.layout_image,
                args.builder_prompt,
            )
        )
    )
