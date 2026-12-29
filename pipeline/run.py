"""The daily model job: check old forecasts, retrain if needed, make new forecasts.

    python -m pipeline.run [all|check|train|predict]
"""

import argparse
import sys

from engine import database, forecasts


def run(step: str = "all", run_id: int | None = None) -> str:
    with database.job("pipeline", run_id) as notes:
        if step in ("all", "check"):
            notes.append(f"Checked {forecasts.check_due()} forecasts against real prices")
        if step != "check":
            _with_spark(step, notes)
    return "\n".join(notes)


def _with_spark(step: str, notes: list[str]) -> None:
    from pipeline import model, spark  # slow to import, and needs Java

    session = spark.session()
    try:
        candles = spark.load_candles(session).cache()
        for horizon in forecasts.HORIZONS:
            reason = "asked to" if step == "train" else model.needs_training(horizon) if step == "all" else None
            if reason:
                notes.append(f"Trained {model.train(candles, horizon)} ({reason})")
                notes.append(f"  On unseen days: {forecasts.track_record(horizon, 'backtest')['verdict']}")
            if step != "train":
                notes.append(f"Made {model.predict(candles, horizon)} new forecasts, {horizon} trading day(s) ahead")
    finally:
        session.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", nargs="?", default="all", choices=["all", "check", "train", "predict"])
    parser.add_argument("--run-id", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        print(run(args.step, args.run_id))
    except (RuntimeError, database.AlreadyRunning) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
