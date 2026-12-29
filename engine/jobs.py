"""Start the heavy forecast job from a screen, and see what ran."""

import subprocess
import sys
import threading

from engine import config, database


def start_forecasts() -> int:
    """Run the Spark pipeline in its own process. Raises AlreadyRunning if one is going."""
    run_id = database.start_job("pipeline")

    def work() -> None:
        done = subprocess.run([sys.executable, "-m", "pipeline.run", "all", "--run-id", str(run_id)],
                              cwd=config.ROOT, capture_output=True, text=True)
        [row] = database.rows("SELECT status FROM job_runs WHERE id = ?", (run_id,))
        if row["status"] == "running":  # it died before it could report
            database.finish_job(run_id, "failed", done.stderr[-2000:] or f"Stopped with code {done.returncode}")
    threading.Thread(target=work, daemon=True).start()
    return run_id


def recent(limit: int = 10) -> list[dict]:
    return database.rows("SELECT * FROM job_runs ORDER BY id DESC LIMIT ?", (limit,))
