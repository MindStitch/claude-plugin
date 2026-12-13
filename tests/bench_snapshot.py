"""Time the whole-turn snapshot on a real repository (development only; not run by pytest).

    uv run python tests/bench_snapshot.py <path to a git work tree> [rounds]

Changes a few files in the work tree the way an agent would (a script rewriting tracked files,
a new file, a deletion) and puts them back afterwards, so use a scratch clone. Prints the raw
time of ``begin`` and ``finish`` in-process (time budget lifted, to see the real cost), and the
UserPromptSubmit and Stop hooks end to end through ``sh scripts/run.sh`` with the real budget
(Python start-up included), which is what Claude Code waits for.
"""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

from mindstitch import credentials, snapshot, store  # noqa: E402
from mindstitch.credentials import Credentials  # noqa: E402

TOKEN = "ms_" + "0123456789abcdef0123456789abcdef" + "_" + "A" * 20 + "b" * 23


def tracked_text_files(root: Path, count: int) -> list[Path]:
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "*.c", "*.ts", "*.py", "*.md"],  # noqa: S607
        capture_output=True,
        check=True,
    ).stdout
    paths = [root / p.decode() for p in out.split(b"\0") if p]
    step = max(1, len(paths) // count)
    return [p for p in paths[::step] if p.is_file() and 0 < p.stat().st_size < 50_000][:count]


def hook(event: str, payload: dict[str, str], env: dict[str, str]) -> float:
    script = str(REPO / "scripts" / "run.sh").replace("\\", "/")
    start = time.perf_counter()
    subprocess.run(
        [shutil.which("sh") or "sh", script, "hook", event],
        input=json.dumps(payload).encode(),
        capture_output=True,
        env=env,
        check=True,
    )
    return time.perf_counter() - start


def main() -> None:
    root = Path(sys.argv[1]).resolve()
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    home = Path(tempfile.mkdtemp(prefix="ms-bench-"))
    os.environ["MINDSTITCH_HOME"] = str(home)
    os.environ["CLAUDE_PROJECT_DIR"] = str(root)
    credentials.save(Credentials(server="http://127.0.0.1:9", token=TOKEN))
    env = {**os.environ, "MINDSTITCH_PYTHON": sys.executable}

    files = tracked_text_files(root, 5)
    originals = {p: p.read_bytes() for p in files}
    new_file = root / "mindstitch_bench_new.txt"
    timings: dict[str, list[float]] = {"begin": [], "finish": [], "hook-ups": [], "hook-stop": []}
    try:
        for i in range(rounds):
            for mode in ("in-process", "hook"):
                session = f"bench-{mode}-{i}"
                payload = {"session_id": session, "cwd": str(root), "prompt_id": f"p{i}"}
                if mode == "in-process":
                    snapshot.BEGIN_BUDGET = snapshot.FINISH_BUDGET = 60.0
                    t = time.perf_counter()
                    state = snapshot.begin(session, f"p{i}", root)
                    timings["begin"].append(time.perf_counter() - t)
                else:
                    timings["hook-ups"].append(hook("user-prompt-submit", payload, env))
                    state = "hook"
                # The "agent": a script rewriting files, a new file, a deletion.
                for p in files[:3]:
                    p.write_bytes(originals[p] + f"\n// bench {i}\n".encode())
                new_file.write_text(f"new {i}\n", encoding="utf-8")
                files[4].unlink()
                if mode == "in-process":
                    t = time.perf_counter()
                    result = snapshot.finish(session, root)
                    timings["finish"].append(time.perf_counter() - t)
                    n = len(result.changes) if result else None
                    print(f"round {i}: begin={state}, finish changes={n}")
                else:
                    timings["hook-stop"].append(hook("stop", payload, env))
                    store.set_state(snapshot._slow_key(root), None)
                for p, data in originals.items():
                    p.write_bytes(data)
                new_file.unlink()
        log = (home / "logs" / "mindstitch.log").read_text(encoding="utf-8")
        print("\nhook log:\n" + "\n".join(line for line in log.splitlines() if "snapshot" in line))
    finally:
        for p, data in originals.items():
            p.write_bytes(data)
        new_file.unlink(missing_ok=True)
        shutil.rmtree(home, ignore_errors=True)

    print(f"\n{root.name}: {rounds} rounds (first round includes cold caches)")
    for name, values in timings.items():
        ms = [round(v * 1000) for v in values]
        median = round(statistics.median(ms))
        print(f"  {name:10} first {ms[0]:5} ms  median {median:5} ms  max {max(ms):5} ms")


if __name__ == "__main__":
    main()
