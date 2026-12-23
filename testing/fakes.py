"""Explicit simulation, never used by a live run."""

import base64
import json

from floorplan_agent.domain.models import Layout, Review


class FakeModel:
    def __init__(self):
        self.calls = []

    async def ask(self, instruction, payload, schema, images=()):
        self.calls.append(payload)
        if schema is Review:
            return Review(passed=True, issues=[], summary="Simulated review, not image evaluation")
        return Layout(rooms=[dict(id="square", label="Square", x=0, y=0, width=2, depth=2)])


class FakeBlender:
    def __init__(self, fail_first=True, fail_always=False):
        self.builds = 0
        self.fail_first, self.fail_always = fail_first, fail_always

    async def execute(self, code):
        if "SCENE_OBSERVATION=" in code:
            return 'SCENE_OBSERVATION={"objects": [], "object_count": 0, "local_view": [true]}'
        if "LAYOUT_OBSERVATION=" in code:
            return "Code executed successfully: LAYOUT_OBSERVATION=" + json.dumps(
                {"room_square": [0, 0, 2, 2]}
            )
        self.builds += 1
        if self.fail_always or (self.fail_first and self.builds == 1):
            raise RuntimeError("Simulated Blender execution failure")
        return "Code executed successfully"

    async def screenshot(self, path):
        # Placeholder PNG explicitly used only in simulation.
        path.write_bytes(
            base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1kAAAAASUVORK5CYII="
            )
        )
        return path
