"""Build a per-robot latency report (PDF) from logs/voice-agent-events.jsonl.

Renders HTML with headless Chrome/Edge, so no extra Python dependency is needed.
Usage: python project_tools/agent_latency_report.py [--log PATH] [--out PATH] [--provider claude]
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import html
import json
import statistics as st
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]
# Skill -> report category. Cast projector is a display device, not a robot.
CATEGORY = {
    "tonypi": "TonyPi (robot)",
    "rospug": "RoSPug (robot)",
    "pugruns": "RoSPug (robot)",
    "cast_projector": "Cast Projector (display device, not a robot)",
}
ORDER = list(dict.fromkeys(CATEGORY.values()))


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * p))]


def fmt_ms(value: float) -> str:
    return f"{value:.0f} ms" if value < 1000 else f"{value / 1000:.1f} s"


def stats_cells(values: list[float]) -> str:
    if not values:
        return "<td colspan=5>no data</td>"
    cells = [len(values), st.median(values), st.mean(values), pct(values, 0.9), max(values)]
    return f"<td>{cells[0]}</td>" + "".join(f"<td>{fmt_ms(v)}</td>" for v in cells[1:])


STAT_HEAD = "<th>n</th><th>p50</th><th>mean</th><th>p90</th><th>max</th>"


def table(head: str, body: list[str]) -> str:
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def load(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def build(rows: list[dict], provider: str) -> str:
    starts = [r for r in rows if r["kind"] == "agent_log" and r["data"].get("provider") == provider]
    t0 = min(r["ts"] for r in starts)
    scope = [r for r in rows if r["ts"] >= t0]
    when = lambda ts: dt.datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d %H:%M")
    model = starts[-1]["data"].get("model")

    tool_skill = {r["data"]["tool"]: r["data"]["skill"] for r in scope if r["kind"] == "tool_call"}
    category_of = lambda tool: CATEGORY.get(tool_skill.get(tool, ""), "Unknown")

    # Per-run accounting.
    runs: dict[str, dict] = collections.defaultdict(
        lambda: {"llm": 0, "calls": 0, "tool": 0, "cats": set(), "total": None, "out": None})
    for r in scope:
        d, kind = r["data"], r["kind"]
        run = d.get("run_id")
        if not run:
            continue
        if kind == "model_decision":
            runs[run]["llm"] += d["duration_ms"]
            runs[run]["calls"] += 1
        elif kind == "tool_result":
            runs[run]["tool"] += d["duration_ms"] or 0
            runs[run]["cats"].add(category_of(d["tool"]))
        elif kind == "response":
            runs[run]["total"] = d["duration_ms"]
        elif kind == "workflow_finished":
            runs[run]["out"] = d["outcome"]
    real = {k: v for k, v in runs.items() if v["llm"] > 0 and v["total"]}

    results = [r["data"] for r in scope if r["kind"] == "tool_result"]
    calls = [r["data"] for r in scope if r["kind"] == "tool_call"]
    results_by_call = {d["call_id"]: d for d in results if d.get("call_id")}

    sections = []
    for cat in ORDER:
        cat_calls = [d for d in calls if category_of(d["tool"]) == cat]
        cat_results = [d for d in results if category_of(d["tool"]) == cat]
        failed = sum(1 for d in cat_results if d["status"] == "failed")
        tools = collections.defaultdict(list)
        for d in cat_results:
            tools[d["tool"]].append(d["duration_ms"] or 0)
        fails = collections.Counter(d["tool"] for d in cat_results if d["status"] == "failed")
        body = []
        for tool, vals in sorted(tools.items(), key=lambda kv: -len(kv[1])):
            zero = 100 * sum(v == 0 for v in vals) / len(vals)
            body.append(f"<tr><td>{html.escape(tool)}</td>{stats_cells(vals)}"
                        f"<td>{zero:.0f}%</td><td>{fails.get(tool, 0)}</td></tr>")
        mcp_table = ""
        if cat.startswith("RoSPug"):
            by_mcp: dict[tuple[str, str], list[float]] = collections.defaultdict(list)
            mcp_fail: collections.Counter = collections.Counter()
            mcp_why: dict[tuple[str, str], str] = {}
            for call in cat_calls:
                if call["tool"] not in ("rospug_call_tool", "pugruns_call_tool"):
                    continue
                result = results_by_call.get(call.get("call_id"))
                if result is None:
                    continue
                key = (call["tool"], (call.get("arguments") or {}).get("tool_name", "?"))
                by_mcp[key].append(result["duration_ms"] or 0)
                if result["status"] == "failed":
                    mcp_fail[key] += 1
                    mcp_why.setdefault(key, str(result["result"])[:90])
            mcp_body = [
                f"<tr><td>{html.escape(k[0].replace('_call_tool', ''))}</td><td>{html.escape(k[1])}</td>"
                f"{stats_cells(v)}<td>{mcp_fail.get(k, 0)}</td></tr>"
                for k, v in sorted(by_mcp.items(), key=lambda kv: (kv[0][0], -len(kv[1])))]
            why = "".join(f"<li><code>{html.escape(k[1])}</code>: {html.escape(w)}</li>"
                          for k, w in mcp_why.items())
            mcp_table = (
                "<h3>Per MCP tool (from <code>tool_name</code> inside <code>*_call_tool</code>)</h3>"
                + table("<th>Skill</th><th>MCP tool</th>" + STAT_HEAD + "<th>failed</th>", mcp_body).replace("<table>", "<table class=l2>")
                + "<p class=note>Read-only tools (<code>list_places</code>, <code>robot_status</code>) cost about one MCP "
                  "round trip (1&ndash;2 s). Action tools run status, action, status (three sessions), "
                  "so they take about 6.5&ndash;9 s. Timeouts near 13 s are the 12 s limit plus a trailing call. "
                  "<code>nav_stop</code> (a stop command) timed out once. Samples are small except "
                  "<code>last_run</code> and <code>dock</code>.</p>"
                + (f"<p class=note>Failure reasons:</p><ul class=note>{why}</ul>" if why else ""))
        single = {k: v for k, v in real.items() if v["cats"] == {cat}}
        mixed = sum(1 for v in real.values() if cat in v["cats"] and len(v["cats"]) > 1)
        turn_rows = ""
        if single:
            turn_rows = table(
                "<th>Per-turn metric (turns using only this category)</th>" + STAT_HEAD,
                [f"<tr><td>End-to-end turn</td>{stats_cells([v['total'] for v in single.values()])}</tr>",
                 f"<tr><td>Claude time</td>{stats_cells([v['llm'] for v in single.values()])}</tr>",
                 f"<tr><td>Tool time</td>{stats_cells([v['tool'] for v in single.values()])}</tr>"])
        outcomes = collections.Counter(v["out"] for v in single.values())
        sections.append(
            f"<section><h2>{html.escape(cat)}</h2>"
            f"<p class=kpi><b>{len(cat_calls)}</b> tool calls &middot; <b>{len(cat_results)}</b> results "
            f"&middot; <b>{failed}</b> failed ({100 * failed / max(1, len(cat_results)):.0f}%) "
            f"&middot; <b>{len(single)}</b> measured turns"
            f"{f' (+{mixed} mixed with another category)' if mixed else ''}</p>"
            + table("<th>Tool</th>" + STAT_HEAD + "<th>0 ms</th><th>failed</th>", body)
            + mcp_table
            + turn_rows
            + (f"<p class=note>Turn outcomes: {dict(outcomes)}</p>" if outcomes else "")
            + "</section>")

    no_tool = {k: v for k, v in real.items() if not v["cats"]}
    all_turn = [v["total"] for v in real.values()]
    all_llm = [v["llm"] for v in real.values()]
    all_tool = [v["tool"] for v in real.values()]
    decisions = [r["data"] for r in scope if r["kind"] == "model_decision" and r["data"]["duration_ms"] > 0]
    claude = table("<th>Metric</th>" + STAT_HEAD, [
        f"<tr><td>One {html.escape(provider)} call (any)</td>{stats_cells([d['duration_ms'] for d in decisions])}</tr>",
        f"<tr><td>Call that issued tool calls</td>{stats_cells([d['duration_ms'] for d in decisions if d['calls']])}</tr>",
        f"<tr><td>Call that gave the final answer</td>{stats_cells([d['duration_ms'] for d in decisions if not d['calls']])}</tr>",
        f"<tr><td>End-to-end turn (all categories)</td>{stats_cells(all_turn)}</tr>",
        f"<tr><td>Claude time per turn</td>{stats_cells(all_llm)}</tr>",
        f"<tr><td>Tool time per turn</td>{stats_cells(all_tool)}</tr>",
        f"<tr><td>Turns with no tool call (chat only)</td>{stats_cells([v['total'] for v in no_tool.values()])}</tr>",
    ])
    share = sum(all_llm) / sum(all_turn)
    errors = collections.Counter(
        (r["data"].get("message") or f"{r['data'].get('stage')} error (no message logged)")[:60]
        for r in scope
        if r["kind"] == "agent_error" and r["data"].get("stage") in ("gemini", "feedback", "phone_transcript"))
    err_rows = "".join(f"<li>{n}&times; {html.escape(m)}</li>" for m, n in errors.most_common(8))

    whisper = [r["data"] for r in rows if r["kind"] == "transcription_timing" and "inference_ms" in r["data"]]
    wrow = lambda label, key: (f"<tr><td>{label}</td><td>{st.median([d[key] for d in whisper]):.1f}</td>"
                               f"<td>{pct([d[key] for d in whisper], .9):.1f}</td>"
                               f"<td>{max(d[key] for d in whisper):.1f}</td></tr>")
    whisper_t = table("<th>Server Whisper field</th><th>p50</th><th>p90</th><th>max</th>", [
        wrow("Audio length (ms)", "audio_ms"), wrow("End-of-speech wait (ms)", "endpoint_ms"),
        wrow("VAD (ms)", "vad_ms"), wrow("Inference (ms)", "inference_ms"),
        wrow("Real-time factor", "rtf")])
    phone_n = sum(1 for r in scope if r["kind"] == "transcript" and r["data"].get("source") == "meta_dat")

    return f"""<!doctype html><meta charset=utf-8><title>Voice agent latency report</title>
<style>
@page {{ size: A4; margin: 16mm 14mm; }}
body {{ font: 10pt/1.4 "Segoe UI", Arial, sans-serif; color:#1b1f24; }}
h1 {{ font-size: 20pt; margin:0 0 2pt; }} h2 {{ font-size: 13pt; margin:0 0 4pt; border-bottom:2px solid #2b5fd9; padding-bottom:2pt; }}
h3 {{ font-size: 10.5pt; margin: 10pt 0 3pt; }}
section {{ margin: 14pt 0; break-inside: avoid-page; }}
table {{ border-collapse: collapse; width:100%; margin:5pt 0; font-size: 8.8pt; }}
th, td {{ border:1px solid #d0d7de; padding:3pt 5pt; text-align:right; }}
th:first-child, td:first-child, .l2 th:nth-child(2), .l2 td:nth-child(2) {{ text-align:left; }} th {{ background:#f1f4f9; }}
.kpi {{ margin:2pt 0 4pt; }} .note, .sub {{ color:#57606a; font-size:8.8pt; }}
.warn {{ background:#fff6e0; border-left:4px solid #e0a100; padding:5pt 8pt; margin:8pt 0; }}
</style>
<h1>Voice agent latency report</h1>
<p class=sub>Source: <code>logs/voice-agent-events.jsonl</code> &middot; {html.escape(provider)} / {html.escape(str(model))}
&middot; scope {when(t0)} to {when(rows[-1]['ts'])} &middot; generated {dt.datetime.now():%Y-%m-%d %H:%M}</p>
<div class=warn><b>Not measured:</b> phone-side transcription time and network hop delay. The phone upload carries
only <code>text</code>, <code>id</code> and an optional JPEG, with no timestamps. Those sections below state what the log
does and does not show.</div>

<h2>Summary</h2>
<ul>
<li><b>{len(real)}</b> measured turns (of {len(runs)} workflow runs; the rest never called the model). Median end-to-end turn
<b>{fmt_ms(st.median(all_turn))}</b>, p90 <b>{fmt_ms(pct(all_turn, .9))}</b>. Claude is {share:.0%} of wall time.</li>
<li>Tool latency differs per category, so per-robot sections follow. The slowest tail is the cast projector (timeouts near 69 s).</li>
<li>A turn is typically 2 model calls and 1 tool call.</li></ul>
{''.join(sections)}
<section><h2>Claude (shared by all robots)</h2>{claude}
<p class=note>Zero-duration model decisions are excluded (stubs or fast paths).
Workflow outcomes (real turns): {dict(collections.Counter(v['out'] for v in real.values()))}.</p>
<h3>Connectivity and delivery errors</h3><ul>{err_rows}</ul></section>
<section><h2>Transcription (shared)</h2>
<p><b>Server Whisper</b> (<code>base.en</code>, beam 1), {len(whisper)} rows, mostly from 2026-12-12 testing before the phone path existed:</p>
{whisper_t}
<p><b>Phone transcription</b>: {phone_n} phone transcripts (<code>source: meta_dat</code>) arrived in this period, with
<b>no timing recorded</b>. Duration of on-phone recognition is unknown.</p></section>
<section><h2>Network hop (shared)</h2>
<p>No send/receive timestamps or RTT exist in the log. Indirect evidence only: the phone drops queued transcripts older
than 3 s and the server drops those older than 8 s. <code>Expired queued utterance</code> occurred twice and feedback calls
to the glasses failed with 502, 409, 400 and a timeout (see error list above). This shows occasional stalls beyond 3 s, not a latency figure.</p>
<p class=note>Proposed fix: add <code>captured_at</code>/<code>recognized_at</code> to the phone upload and a ping endpoint (needs approval, changes the /transcript contract).</p></section>
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", type=Path, default=ROOT / "logs" / "voice-agent-events.jsonl")
    parser.add_argument("--out", type=Path, default=ROOT / "refdocs" / "agent-latency-report.pdf")
    parser.add_argument("--provider", default="claude")
    args = parser.parse_args()
    page = build(load(args.log), args.provider)
    browser = next((b for b in BROWSERS if Path(b).is_file()), None)
    if browser is None:
        raise SystemExit("Chrome or Edge not found")
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "report.html"
        source.write_text(page, encoding="utf-8")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([browser, "--headless=new", "--disable-gpu", f"--user-data-dir={tmp}/profile",
                        "--no-pdf-header-footer", f"--print-to-pdf={args.out}", source.as_uri()],
                       check=True, timeout=120)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
