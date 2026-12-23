"""Assemble editable instructions with the single source Blender template."""

from pathlib import Path


def load_builder_prompt(directory: Path) -> str:
    instructions = (directory / "build_prompt.txt").read_text(encoding="utf-8")
    template = (directory / "code_template.py").read_text(encoding="utf-8")
    return instructions.rstrip() + "\n\n" + template
