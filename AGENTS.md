# Repository Guidelines

## Project Structure

- `android/app/src/main/kotlin/com/glassesstream/` contains the Kotlin app, including capture pipelines and media and telemetry uplinks. Android resources live in `android/app/src/main/res/`.
- `server/telemetry/app/` receives IMU samples and events. `server/relay/` handles the FFmpeg media relay, and `server/mediamtx/` contains ingest and recording configuration. `start-all.sh` launches `server/relay/app_task8.py`.
- `gpu/glasses_reader/` provides session readers, synchronization, and calibration. `project_tools/` contains synthetic publishers and capture checks. See `refdocs/TECH-01-architecture-and-contracts.md` for shared protocol contracts.
- `voice_agent/` contains the voice runtime and tests. All voice-agent skills belong under `voice_agent/skills/<skill_name>/`, with instructions in `skills.md`, implementation in `skill.py`, and actions in `tools.py`. Current skills include `tonypi/` and `cast_projector/`.

## Build and Development Commands

- `./start-all.sh` starts the local streaming stack and the configured voice agent. Use `./check-services.sh` to check the backend and `./stop-all.sh` to shut everything down. The voice agent requires `GEMINI_API_KEY` in `voice_agent/.env` or the environment; its log and PID are `/tmp/voice_agent.log` and `/tmp/voice_agent.pid`.
- `cd android && ./gradlew assembleDebug testDebugUnitTest` builds the debug APK and runs JVM unit tests. Run `./gradlew installDebug` from `android/` to install on an ADB-connected device.
- From each of `server/telemetry/` and `gpu/`, run `python -m pip install -e '.[dev]'` in a virtual environment, then `python -m pytest -q`.
- Run `ruff check .` from each Python package directory to use its Ruff configuration.
- From `voice_agent/`, install dependencies with `python -m pip install -r requirements.txt` and run `python -m unittest discover -s tests`.

Add voice-agent skills under `voice_agent/skills/<skill_name>/`. The launcher discovers packages that export `create_skill(settings, *, dry_run)` from `skill.py`. Keep device actions in the skill package and shared code in the voice runtime. `project_tools/` is reserved for project utilities and test scripts.

## Voice Agent Routing

- Gemini selects tools and arguments for normal spoken requests. Do not hardcode spoken phrases, regexes, or local fallback plans that select tools or build action sequences.
- LangGraph executes Gemini's tool calls in order, validates arguments, and stops a sequence on failure or cancellation. Give Gemini the results before it chooses dependent steps or reports completion.
- Keep tool definitions and robot calibration in the skill and MCP implementation. Speech vocabulary helps transcription only. The explicit emergency stop and workflow cancel are local so they can interrupt a running command.

## Coding Style

Use four-space indentation, Python 3.11+ with type hints and `snake_case`, and official Kotlin style with `PascalCase` types and `camelCase` functions. Both Python packages configure Ruff with a 100-character line length. Use structured Kotlin coroutines, keep SDK collectors nonblocking, and route clock reads through `Clocks`.

## Testing

Put pytest regressions in `server/telemetry/tests/` or `gpu/tests/` using `test_*.py` files and `test_*` functions. Put Android JUnit 4 tests in `android/app/src/test/kotlin/` and name classes `*Test`. For Android capture changes, run the mock-device workflow and record applicable checks from `refdocs/TECH-06-testing-and-operations.md`.

## Commits and Pull Requests

Use short, imperative subjects like `Fix FFmpeg HEVC parsing`. Describe the change and verification in the PR, link relevant issues, and attach screenshots for visible Android UI changes. Keep local `.env` files, signing keys, and generated captures out of commits.
