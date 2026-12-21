"""Launch the glasses agent with the enabled skill packages."""
import argparse
import os
import shutil
import sys
from pathlib import Path

from agent import VoiceAgent, listen_rtsp, load_local_env, record_event
from model_loader import load_model
from skills.registry import load_skills
from text_input import serve_text_commands
from vision import FrameCache


def configure_ffmpeg(settings: dict[str, str]) -> None:
    """Use an installed FFmpeg or the executable packaged with imageio-ffmpeg."""
    if settings.get("FFMPEG_PATH"):
        os.environ["FFMPEG_PATH"] = settings["FFMPEG_PATH"]
    elif shutil.which("ffmpeg") is None:
        try:
            from imageio_ffmpeg import get_ffmpeg_exe
            os.environ["FFMPEG_PATH"] = get_ffmpeg_exe()
        except (ImportError, RuntimeError):
            pass


def main() -> int:
    settings = load_local_env()
    configure_ffmpeg(settings)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot-host", default=settings.get("TONYPI_HOST", "192.168.1.9"))
    parser.add_argument(
        "--projector-sink-name",
        default=settings.get("CAST_SINK_NAME", "DBOD02"),
        help="Google Cast receiver name (default: DBOD02)",
    )
    parser.add_argument("--model", default=None, help="override the selected provider's model")
    parser.add_argument("--llm-provider", choices=("gemini", "qwen", "claude", "minicpm"),
                        default=settings.get("LLM_PROVIDER", "gemini").lower())
    parser.add_argument(
        "--thinking-level", choices=("minimal", "low", "medium", "high"),
        default=settings.get("GEMINI_THINKING_LEVEL", "high"),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="use the skills' dry-run mode without operating devices",
    )
    parser.add_argument(
        "--no-feedback", action="store_true", help="do not speak to glasses"
    )
    parser.add_argument(
        "--text",
        action="append",
        help="test final transcription without RTSP or speech recognition; repeatable",
    )
    parser.add_argument("--image", type=Path, help="JPEG frame for testing visual commands")
    parser.add_argument("--transcription-test", action="store_true",
                        help="Transcribe all glasses speech and report wakes without executing commands")
    args = parser.parse_args()
    settings.update(TONYPI_HOST=args.robot_host, CAST_SINK_NAME=args.projector_sink_name)
    skills = []
    frame_cache = None
    try:
        if args.transcription_test:
            from speech import WakeWhisper
            from agent import _listen_audio
            settings["TRANSCRIPTION_TEST"] = "1"
            transcriber = (load_model(settings, provider="minicpm")
                           if args.llm_provider == "minicpm" else None)
            speech = WakeWhisper(settings, record_event, transcriber=transcriber)
            record_event("transcription_test_status", {"state": "ready"})
            print("Transcription test ready: no commands will execute.", flush=True)
            try:
                from types import SimpleNamespace
                test_agent = SimpleNamespace(
                    skills=[], handle_text=lambda text: "Transcription test mode: commands disabled.",
                    speech_mode="transcription_test",
                    speech_backend="wake_minicpm" if transcriber else "wake_whisper",
                    speech_model=speech.model_name,
                )
                with serve_text_commands(test_agent):
                    _listen_audio(None, speech=speech)
            finally:
                speech.close()
            return 0
        router = load_model(settings, provider=args.llm_provider, model=args.model,
                            thinking_level=args.thinking_level)
        skills = load_skills(settings, dry_run=args.dry_run)
        print(f"{args.llm_provider} model={router.model} thinking={router.thinking_level}; "
              f"skills={', '.join(skill.identifier for skill in skills)}", flush=True)
        record_event("agent_log", {"level": "info", "message": "Voice agent started",
                                   "provider": args.llm_provider, "model": router.model,
                                   "skills": [skill.identifier for skill in skills]})
        frame_capture = (lambda session_id: args.image.read_bytes()) if args.image else None
        if not args.text and not args.image:
            frame_cache = FrameCache()
            frame_capture = frame_cache.get
        options = {"feedback": not args.no_feedback}
        if frame_capture:
            options["frame_capture"] = frame_capture
        agent = VoiceAgent(router, skills, **options)
        if args.text:
            for text in args.text:
                agent.handle_transcript(text)
        else:
            with serve_text_commands(agent):
                listen_rtsp(agent)
    except (ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Agent stopped", flush=True)
    finally:
        if frame_cache is not None:
            frame_cache.close()
        for skill in skills:
            skill.reset()
    return 0


if __name__ == "__main__":
    sys.exit(main())
