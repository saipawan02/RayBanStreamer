"""Load enabled skill packages and index their Gemini function declarations."""

from importlib import import_module
from pathlib import Path
from typing import Any


def load_skills(settings: dict[str, str], *, dry_run: bool) -> list[Any]:
    root = Path(__file__).resolve().parent
    packages = {path.parent.name for path in root.glob("*/skill.py")}
    configured = settings.get("VOICE_AGENT_SKILLS", "")
    enabled = {name.strip() for name in configured.split(",") if name.strip()} or packages
    if missing := enabled - packages:
        raise ValueError(f"Unknown enabled skills: {', '.join(sorted(missing))}")

    skills = []
    try:
        for name in sorted(enabled):
            try:
                module = import_module(f"skills.{name}.skill")
                skills.append(module.create_skill(settings, dry_run=dry_run))
            except Exception as error:
                raise RuntimeError(f"Could not load skill '{name}' ({type(error).__name__})") from error
        index_tools(skills)
        return skills
    except Exception:
        for skill in skills:
            skill.reset()
        raise


def index_tools(skills) -> dict[str, tuple[Any, dict]]:
    indexed = {}
    identifiers = set()
    for skill in skills:
        if skill.identifier in identifiers:
            raise ValueError(f"Duplicate skill identifier: {skill.identifier}")
        identifiers.add(skill.identifier)
        for schema in skill.tool_schemas:
            name = schema["name"]
            if name in indexed or name in {"identify_device", "request_camera_view"}:
                raise ValueError(f"Duplicate or reserved skill tool: {name}")
            indexed[name] = (skill, schema)
    return indexed
