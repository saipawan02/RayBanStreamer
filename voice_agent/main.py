"""Launch the glasses agent with the enabled skill packages."""
import argparse
import os
import shutil
import sys
from pathlib import Path

from agent import MODEL_PATH, GeminiRouter, VoiceAgent, listen_rtsp, load_local_env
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
    parser.add_argument(
        "--model", default=settings.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    )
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
        help="test final transcription without RTSP or Vosk; repeatable",
    )
    parser.add_argument(
        "--open-vocabulary", action="store_true",
        help="recognize freely worded requests without restricting them to skill phrases",
    )
    parser.add_argument("--image", type=Path, help="JPEG frame for testing visual commands")
    args = parser.parse_args()
    settings.update(TONYPI_HOST=args.robot_host, CAST_SINK_NAME=args.projector_sink_name)
    skills = []
    frame_cache = None
    try:
        router = GeminiRouter(settings.get("GEMINI_API_KEY", ""), args.model, args.thinking_level)
        skills = load_skills(settings, dry_run=args.dry_run)
        print(f"Gemini model={router.model} thinking={router.thinking_level}; "
              f"skills={', '.join(skill.identifier for skill in skills)}", flush=True)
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
                listen_rtsp(agent, MODEL_PATH, open_vocabulary=args.open_vocabulary)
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
