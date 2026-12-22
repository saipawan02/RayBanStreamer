"""Choose the voice agent's model provider from environment settings."""

from agent import GeminiRouter, QwenRouter
from claude_router import ClaudeRouter
from minicpm_router import MiniCPMRouter


def load_model(settings: dict[str, str], *, provider: str | None = None,
               model: str | None = None, thinking_level: str | None = None):
    selected = (provider or settings.get("LLM_PROVIDER", "gemini")).strip().lower()
    if selected == "gemini":
        return GeminiRouter(settings.get("GEMINI_API_KEY", ""),
                            model or settings.get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
                            thinking_level or settings.get("GEMINI_THINKING_LEVEL", "high"))
    if selected == "qwen":
        return QwenRouter(settings.get("QWEN_URL", "http://192.168.1.2:8010/v1/chat/completions"),
                          model or settings.get("QWEN_MODEL", "qwen4-35b-a3b"),
                          settings.get("QWEN_API_KEY", ""),
                          int(settings.get("QWEN_MAX_TOKENS", "512")),
                          int(settings.get("QWEN_IMAGE_MAX_DIM", "768")),
                          settings.get("QWEN_REASONING_EFFORT", "none"))
    if selected == "claude":
        return ClaudeRouter(settings.get("ANTHROPIC_API_KEY") or settings.get("CLAUDE_API_KEY", ""),
                            model or settings.get("CLAUDE_MODEL", "claude-sonnet-4-6"),
                            settings.get("CLAUDE_EFFORT", "low"))
    if selected == "minicpm":
        return MiniCPMRouter(settings.get("MINICPM_URL", "https://192.168.1.2:8006"),
                             insecure=settings.get("MINICPM_INSECURE", "0") == "1",
                             token=settings.get("MINICPM_TOKEN", ""),
                             max_new_tokens=int(settings.get("MINICPM_MAX_NEW_TOKENS", "512")))
    raise ValueError(f"Unsupported LLM_PROVIDER: {selected}. Use gemini, qwen, claude, or minicpm.")
