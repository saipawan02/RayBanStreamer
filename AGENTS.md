# Repository Guidelines

## Project Structure

- `android/app/src/main/kotlin/com/glassesstream/` contains the Kotlin app, including capture pipelines and media and telemetry uplinks. Android resources live in `android/app/src/main/res/`.
- `server/telemetry/app/` receives IMU samples and events. `server/relay/` handles the FFmpeg media relay, and `server/mediamtx/` contains ingest and recording configuration. `start-all.sh` launches `server/relay/app_task8.py`.
- `gpu/glasses_reader/` provides session readers, synchronization, and calibration. `tools/` contains synthetic publishers and capture checks. See `refdocs/TECH-01-architecture-and-contracts.md` for shared protocol contracts.

## Build and Development Commands

- `./start-all.sh` starts the local streaming stack. Use `./check-services.sh` to check it and `./stop-all.sh` to shut it down.
- `cd android && ./gradlew assembleDebug testDebugUnitTest` builds the debug APK and runs JVM unit tests. Run `./gradlew installDebug` from `android/` to install on an ADB-connected device. A fresh checkout needs the ignored Gradle wrapper JAR or a compatible local Gradle installation.
- From each of `server/telemetry/` and `gpu/`, run `python -m pip install -e '.[dev]'` in a virtual environment, then `python -m pytest -q`.
- Run `ruff check server gpu tools` from the repository root to lint Python code.

## Coding Style

Use four-space indentation, Python 3.11+ with type hints and `snake_case`, and official Kotlin style with `PascalCase` types and `camelCase` functions. Both Python packages configure Ruff with a 100-character line length. Use structured Kotlin coroutines, keep SDK collectors nonblocking, and route clock reads through `Clocks`.

## Testing

Put Python regressions in `server/telemetry/tests/` or `gpu/tests/` using `test_*.py` files and `test_*` functions. For Android capture changes, run the mock-device workflow and record applicable checks from `refdocs/TECH-06-testing-and-operations.md`.

## Commits and Pull Requests

Use short, imperative subjects like `Fix FFmpeg HEVC parsing`. Describe the change and verification in the PR, link relevant issues, and attach screenshots for visible Android UI changes. Keep local `.env` files, signing keys, and generated captures out of commits.
