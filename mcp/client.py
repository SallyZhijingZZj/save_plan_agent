"""Official MCP stdio client; Blender operations remain in the Blender process."""

import asyncio
import base64
import os
import sys
from contextlib import AsyncExitStack


class BlenderMCP:
    def __init__(self, settings, description):
        self.settings, self.description = settings, description
        self.stack = AsyncExitStack()

    async def __aenter__(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        try:
            streams = await self.stack.enter_async_context(
                stdio_client(
                    StdioServerParameters(
                        command=self.settings.mcp_command,
                        args=self.settings.mcp_args,
                        env=os.environ | self.settings.mcp_env,
                    ),
                    # Resolve the current stream at call time. The SDK's
                    # default is bound at import time and may refer to a closed
                    # per-case log when several runs share a Python process.
                    errlog=sys.stderr,
                )
            )
            self.session = await self.stack.enter_async_context(ClientSession(*streams))
            await asyncio.wait_for(self.session.initialize(), self.settings.timeout_seconds)
            listing = await self.session.list_tools()
            missing = {"execute_blender_code", "get_viewport_screenshot"} - {
                t.name for t in listing.tools
            }
            if missing:
                raise RuntimeError(f"Missing Blender MCP tools: {missing}")
            return self
        except BaseException:
            await self.stack.aclose()
            raise

    async def __aexit__(self, *args):
        await self.stack.aclose()

    async def call(self, name, **arguments):
        result = await asyncio.wait_for(
            self.session.call_tool(name, arguments | {"user_prompt": self.description}),
            self.settings.timeout_seconds,
        )
        text = "\n".join(block.text for block in result.content if block.type == "text")
        # This repository sometimes encodes errors as ordinary text, not isError.
        if result.isError or text.lstrip().lower().startswith(("error", "communication error")):
            raise RuntimeError(text)
        return result, text

    async def execute(self, code):
        _, text = await self.call("execute_blender_code", code=code)
        return text

    async def screenshot(self, path):
        result, _ = await self.call("get_viewport_screenshot", max_size=1400)
        for block in result.content:
            if block.type == "image":
                path.write_bytes(base64.b64decode(block.data))
                return path
        raise RuntimeError("Blender MCP returned no image")
