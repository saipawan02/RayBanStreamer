# TonyPi red ball search and approach

This standalone script uses the Watchtower-Lite onboard camera stream
(`http://127.0.0.1:8081/stream`) and control service (port 8082). It sweeps by
turning right in short pulses until a round red region appears (continuous by
default), aligns it in
the camera view, then advances in short pulses while rechecking the image. It
sends `stand` after each pulse and when it stops.

Run on TonyPi with Watchtower-Lite already running:

```bash
python3 red_scanner.py
```

Create a virtual environment and install dependencies:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python red_scanner.py
```

Use `--no-move` to check only the current view. To run from another machine,
pass `--host 192.168.1.9` (replace with TonyPi's address). The ports must be
reachable. Keep the route to the ball clear while TonyPi moves.

The stopping distance is approximated from how much of the camera image the
ball occupies. Adjust `--stop-area-fraction` for the camera mount and ball size;
the default is `0.16`. `--steps` optionally limits the search turns (default
`0`, search until found), and
`--max-approach-steps` limits forward/correction pulses. If the ball leaves the
camera view, the script stops instead of continuing blindly. It prints a status
to the terminal; it does not speak aloud or measure actual distance.
