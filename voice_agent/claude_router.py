"""Anthropic Messages API adapter for the shared voice-agent workflow."""

import base64
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from agent import (GeminiError, GeminiRouter, TransientGeminiError,
                   previous_turn_steps, visual_skill)
from prompt import SYSTEM_PROMPT, named_visual_targets, skill_catalog
from vision_references import reference_parts

CLAUDE_URL = "https://api.anthropic.com/v1/messages"


class ClaudeRouter(GeminiRouter):
    def __init__(self, api_key: str, model: str, effort: str = "low"):
        if not api_key:
            raise ValueError("Set ANTHROPIC_API_KEY in the environment or voice_agent/.env")
        if effort not in {"low", "medium", "high", "xhigh", "max"}:
            raise ValueError("CLAUDE_EFFORT must be low, medium, high, xhigh, or max")
        self.api_key = api_key
        self.model = model
        self.effort = effort
        self.thinking_level = effort

    @staticmethod
    def _parts(parts: list[dict]) -> list[dict]:
        converted = []
        for part in parts:
            if part.get("type") == "text":
                converted.append({"type": "text", "text": part["text"]})
            elif part.get("type") == "image":
                converted.append({"type": "image", "source": {
                    "type": "base64", "media_type": part.get("mime_type", "image/jpeg"),
                    "data": part["data"],
                }})
        return converted

    def route(self, command: str, skills, *, connected: str | None, frame: bytes | None,
              history: list[dict] | None = None, timeout: float = 30,
              recent_view: str | None = None, glasses_available: bool = True,
              recent_turns: tuple[tuple[str, str], ...] = ()) -> dict | None:
        tools = [schema for skill in skills for schema in skill.tool_schemas]
        visual = [skill.identifier for skill in skills if visual_skill(skill)]
        if visual and (glasses_available or frame is not None):
            tools.append({"type": "function", "name": "identify_device",
                          "description": "Identify one clearly visible registered robot in the current glasses frame. "
                                         "Use unclear if no single robot can be identified.",
                          "parameters": {"type": "object", "properties": {
                              "target": {"type": "string", "enum": [*visual, "unclear"]},
                              "answer": {"type": "string"}}, "required": ["target", "answer"]}})
            if glasses_available:
                tools.append({"type": "function", "name": "request_camera_view",
                              "description": "Read a fresh frame from the user's glasses camera.",
                              "parameters": {"type": "object", "properties": {}}})
        streams = ", ".join(resource["name"] for skill in skills
                            for resource in getattr(skill, "stream_resources", ())
                            if resource.get("name"))
        prompt = (f"{SYSTEM_PROMPT}\n\nConnected visual device: {connected or 'none'} "
                  "(connection state is not target selection).\n"
                  f"Robots named in this request: {', '.join(named_visual_targets(command, skills)) or 'none'}. "
                  "Use a named robot's tools for its robot requests.\n"
                  f"Most recent camera viewpoint: {recent_view or 'none'}. "
                  "This identifies the source of the previous view, not a current image.\n"
                  f"Glasses camera available: {glasses_available}.\n"
                  f"Published stream names: {streams or 'none'}.\n"
                  f"Registered skills:\n{skill_catalog(skills)}")
        if not history:
            content = [{"type": "text", "text": command}]
            if frame is not None:
                if visual and not named_visual_targets(command, skills):
                    content.append({"type": "text", "text": "Current glasses frame to identify:"})
                content.append({"type": "image", "data": base64.b64encode(frame).decode(),
                                "mime_type": "image/jpeg"})
                if visual and not named_visual_targets(command, skills):
                    content.extend(reference_parts(skills))
            history = [*previous_turn_steps(recent_turns),
                       {"type": "user_input", "content": content}]
        messages: list[dict] = []
        for item in history:
            kind = item.get("type")
            if kind == "user_input":
                messages.append({"role": "user", "content": self._parts(item["content"])})
            elif kind == "model_output":
                content = self._parts(item.get("content", []))
                if content:
                    messages.append({"role": "assistant", "content": content})
            elif kind == "function_call":
                block = {"type": "tool_use", "id": item["id"], "name": item["name"],
                         "input": item["arguments"]}
                if messages and messages[-1]["role"] == "assistant":
                    messages[-1]["content"].append(block)
                else:
                    messages.append({"role": "assistant", "content": [block]})
            elif kind == "function_result":
                content = self._parts(item["result"])
                block = {"type": "tool_result", "tool_use_id": item["call_id"],
                         "content": content or [{"type": "text", "text": "No result."}]}
                if messages and messages[-1]["role"] == "user" and all(
                    part.get("type") == "tool_result" for part in messages[-1]["content"]
                ):
                    messages[-1]["content"].append(block)
                else:
                    messages.append({"role": "user", "content": [block]})
        payload = {"model": self.model, "max_tokens": 2048, "system": prompt,
                   "output_config": {"effort": self.effort},
                   "messages": messages,
                   "tools": [{"name": tool["name"], "description": tool["description"],
                              "input_schema": tool["parameters"]} for tool in tools]}
        request = Request(CLAUDE_URL, data=json.dumps(payload).encode(), method="POST",
                          headers={"x-api-key": self.api_key,
                                   "anthropic-version": "2023-06-01",
                                   "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=max(0.1, min(timeout, 90))) as response:
                result = json.load(response)
        except HTTPError as error:
            detail = {401: "Claude rejected the API key.",
                      403: "Claude denied API access.",
                      404: "Claude could not find the configured model.",
                      429: "Claude is rate limited. Try again shortly."}.get(
                          error.code, f"Claude returned HTTP {error.code}.")
            if error.code in {429, 502, 503, 504}:
                raise TransientGeminiError(detail) from error
            raise GeminiError(detail) from error
        except TimeoutError as error:
            raise TransientGeminiError("Claude took too long to respond.") from error
        except (OSError, URLError) as error:
            raise GeminiError("I could not reach Claude. Check the internet connection.") from error
        except ValueError as error:
            raise GeminiError("Claude returned an unreadable response.") from error
        if result.get("stop_reason") == "max_tokens":
            raise GeminiError("Claude's response exceeded the configured token limit.")
        content = result.get("content") or []
        calls = []
        progress = " ".join(block.get("text", "") for block in content
                            if block.get("type") == "text").strip()
        for block in content:
            if block.get("type") == "tool_use":
                if not isinstance(block.get("id"), str) or not block["id"] or not isinstance(
                    block.get("input"), dict
                ) or not isinstance(block.get("name"), str):
                    raise GeminiError("Claude returned an invalid tool call.")
                calls.append({"type": "function_call", "id": block["id"],
                              "name": block["name"], "arguments": block["input"]})
        if calls:
            commentary = ([{"type": "model_output", "content": [{"type": "text", "text": progress}]}]
                          if progress else [])
            continuation = [*history, *commentary, *calls]
            if len(calls) == 1:
                return {**calls[0], "history": continuation, "progress": progress}
            return {"calls": calls, "history": continuation, "progress": progress}
        return {"answer": progress} if progress else None
