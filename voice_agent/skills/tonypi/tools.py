"""TonyPi's stateless JSON-RPC balance service."""

import base64
import json
from threading import Event
from urllib.request import Request, urlopen

from workflow import ToolFailure, ToolFramesResult, ToolImageResult


class TonyPiTools:
    def __init__(self, base_url: str, *, dry_run: bool = False):
        self.base_url = base_url.rstrip("/")
        self.dry_run = dry_run
        self.connected = False
        self.guide = ""

    def _rpc(self, method: str, params: dict, timeout: int = 5) -> dict:
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        request = Request(self.base_url + "/mcp", json.dumps(body).encode(),
                          {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        with urlopen(request, timeout=timeout) as response:
            reply = json.load(response)
        if not isinstance(reply, dict) or not isinstance(reply.get("result"), dict):
            raise ValueError("Invalid MCP reply")
        return reply["result"]

    def catalog(self, defaults: list[dict]) -> list[dict]:
        # Retain local bounds and allowlist even if the robot adds new tools.
        schemas = {item["name"]: item.copy() for item in defaults}
        if not self.dry_run:
            try:
                with urlopen(self.base_url + "/skills.md", timeout=3) as response:
                    self.guide = "\n" + response.read().decode("utf-8")
                remote = self._rpc("tools/list", {})["tools"]
                schemas = {item["name"]: dict(schemas[item["name"]], description=item["description"])
                           for item in remote if item["name"] in schemas}
            except (OSError, ValueError, KeyError, TypeError):
                # Keep the voice agent usable when the robot is powered off.
                pass
        for item in schemas.values():
            item["parameters"] = dict(item["parameters"], additionalProperties=False)
        return list(schemas.values())

    def _invoke(self, name: str, arguments: dict):
        result = self._rpc("tools/call", {"name": name, "arguments": arguments},
                           timeout=125 if name in {"balanced_move", "do_action", "look_around"} else 5)
        lines, frames = [], []
        for part in result["content"]:
            if part["type"] == "text":
                lines.append(part["text"])
            elif part["type"] == "image":
                jpeg = base64.b64decode(part["data"], validate=True)
                if not jpeg.startswith(b"\xff\xd8"):
                    raise ValueError("Invalid JPEG")
                frames.append((lines[-1] if lines else f"View {len(frames)+1}", jpeg))
        text = "\n".join(lines)
        if result.get("isError"):
            return ToolFailure(text or "TonyPi reported an error.")
        if frames:
            if len(frames) == 1:
                return ToolImageResult(text or "TonyPi camera", frames[0][1])
            return ToolFramesResult(text or "TonyPi views", tuple(frames))
        if not text or name in {"camera_snapshot", "look_around"}:
            return ToolFailure(text or "TonyPi returned no result.")
        if text.lstrip().startswith("{"):
            data = json.loads(text)
            if data.get("ok") is False or data.get("state") in ("fall", "unsteady", "failed"):
                return ToolFailure(text)
        return text

    def _with_status(self, name: str, result, cancel: Event):
        if cancel.is_set():
            return ToolFailure("Workflow stopped.")
        try:
            status = self._invoke("balance_status", {})
            if isinstance(status, ToolFailure):
                raise ValueError("unhealthy")
            state = json.loads(status)
            if state.get("state") != "running" or state.get("phase") != "balance":
                return ToolFailure(f"TonyPi returned from {name} but is not ready. "
                                   f"Do not repeat the action. Status: {status}")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.connected = False
            return ToolFailure(f"TonyPi returned from {name} but follow-up status failed. "
                               "Check the robot before retrying.")
        summary = {k: state[k] for k in ("state", "phase", "job", "head", "holding") if k in state}
        text = f"{getattr(result, 'text', result)}\nFollow-up status: {json.dumps(summary)}"
        if isinstance(result, (ToolImageResult, ToolFramesResult)):
            return result._replace(text=text)
        return text

    def call(self, name: str, arguments: dict, cancel: Event):
        if self.dry_run:
            if name == "balance_status":
                self.connected = True
                return "TonyPi is balancing (dry run)."
            if name == "do_action":
                return f"TonyPi would {arguments['name']}."
            return f"Dry run: TonyPi {name} {arguments}"
        try:
            motion = name in {"balanced_move", "do_action", "look_around", "move_head", "center_head"}
            if motion:
                if arguments.get("wait") is False:
                    return ToolFailure("TonyPi motion requires waiting for completion.")
                status = self._invoke("balance_status", {})
                if isinstance(status, ToolFailure):
                    return status
                state = json.loads(status)
                if state.get("state") != "running" or state.get("phase") != "balance":
                    return ToolFailure("TonyPi is not ready for movement. " + status)
                self.connected = True
                if cancel.is_set():
                    return ToolFailure("Workflow stopped.")
            result = self._invoke(name, arguments)
            if name in {"do_action", "balanced_move"} and not isinstance(result, ToolFailure):
                receipt = json.loads(result)
                job = receipt.get("job", receipt)
                if not isinstance(job, dict) or job.get("state") not in ("done", "completed"):
                    return ToolFailure("TonyPi has not confirmed completion. Check its status before retrying.")
            if motion and not isinstance(result, ToolFailure):
                return self._with_status(name, result, cancel)
            if name == "balance_status":
                self.connected = not isinstance(result, ToolFailure)
            return result
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            if name == "balance_status" and isinstance(error, OSError):
                return ToolFailure("TonyPi status service is unreachable.")
            return ToolFailure(f"TonyPi did not confirm {name} ({type(error).__name__}).")
