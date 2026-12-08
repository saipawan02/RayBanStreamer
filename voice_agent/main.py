"""Launch the glasses agent with the TonyPi skill."""
import argparse
import os
import sys
from pathlib import Path

from agent import MODEL_PATH, GeminiRouter, VoiceAgent, listen_rtsp, load_local_env
from skills.cast_projector.skill import CastProjectorSkill
from skills.tonypi.skill import TonyPiSkill
from vision import FrameCache


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot-host", default="192.168.1.9")
    parser.add_argument(
        "--projector-sink-name",
        default=os.environ.get("CAST_SINK_NAME", "DBOD02"),
        help="Google Cast receiver name (default: DBOD02)",
    )
    parser.add_argument(
        "--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print robot actions without contacting TonyPi",
    )
    parser.add_argument(
        "--no-feedback", action="store_true", help="do not speak to glasses"
    )
    parser.add_argument(
        "--text",
        action="append",
        help="test final transcription without RTSP or Vosk; repeatable",
    )
    parser.add_argument("--image", type=Path, help="JPEG frame for testing visual commands")
    args = parser.parse_args()
    load_local_env()
    skills = []
    frame_cache = None
    try:
        router = GeminiRouter(os.environ.get("GEMINI_API_KEY", ""), args.model)
        skills = [
            TonyPiSkill(args.robot_host, dry_run=args.dry_run),
            CastProjectorSkill(sink_name=args.projector_sink_name),
        ]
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
            listen_rtsp(agent, MODEL_PATH)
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
