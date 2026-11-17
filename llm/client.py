"""Model boundary: structured text generation and optional image inputs."""
import base64
import json
import mimetypes
from pathlib import Path
from openai import AsyncOpenAI


class ModelClient:
    def __init__(self, model: str, timeout: float):
        self.model = model
        self.client = AsyncOpenAI(timeout=timeout, max_retries=1)
        self.usage = []

    async def ask(self, instruction, payload, schema, images=()):
        # JSON mode checks input messages as well as the instructions field.
        content = [{"type": "input_text", "text": "Return a JSON object for this request:\n" + json.dumps(payload)}]
        for path in images:
            mime = mimetypes.guess_type(str(path))[0] or "image/png"
            encoded = base64.b64encode(Path(path).read_bytes()).decode("ascii")
            content.append({"type": "input_image", "image_url": f"data:{mime};base64,{encoded}"})
        response = await self.client.responses.create(
            model=self.model,
            instructions=instruction + " Return only a JSON object matching this schema: " + json.dumps(schema.model_json_schema()),
            input=[{"role": "user", "content": content}],
            text={"format": {"type": "json_object"}},
            max_output_tokens=10000,
            store=False,
        )
        self.usage.append(response.usage.model_dump() if response.usage else {})
        return schema.model_validate_json(response.output_text)

    async def close(self):
        await self.client.close()
