"""Trains the price model with Spark ML and writes forecasts.

How we avoid fooling ourselves:
  1. The last 30% of days is cut into three windows, in time order. The model only trains on rows whose
     answer was already known before the window starts.
  2. Windows 1 and 2 choose the algorithm and the width of the likely range.
  3. Window 3 is used once, to report how good the choice is. Its forecasts are saved as 'backtest'.
"""

import json
import shutil
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
from pyspark.ml import Pipeline, PipelineModel
from pyspark.ml.feature import VectorAssembler
from pyspark.ml.regression import GBTRegressor, LinearRegression
from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from engine import config, database, forecasts
from pipeline import features

MIN_DATES = 200
RETRAIN_AFTER_DAYS = 30
RANGE = (0.1, 0.9)  # the likely range should hold the real price about 80% of the time


def _algorithms() -> dict:
    shared = {"featuresCol": "features", "labelCol": "target", "predictionCol": "guess"}
    return {
        "linear": LinearRegression(regParam=0.1, elasticNetParam=0.0, **shared),
        "boosted_trees": GBTRegressor(maxDepth=3, maxIter=25, stepSize=0.05, subsamplingRate=0.7, seed=7, **shared),
    }


def _fit(algorithm, rows: DataFrame) -> PipelineModel:
    return Pipeline(stages=[VectorAssembler(inputCols=features.FEATURES, outputCol="features"), algorithm]).fit(rows)


def _guess(model: PipelineModel, rows: DataFrame) -> pd.DataFrame:
    return model.transform(rows).select(*features.KEYS, "target", "target_date", "guess").toPandas()


def _windows(dates: list[str]) -> list[tuple[str, str]]:
    """Three test windows as (first day, last day), covering the last 30% of days."""
    tail = dates[int(len(dates) * 0.7):]
    return [(str(part[0]), str(part[-1])) for part in np.array_split(tail, 3)]


def _prices(guesses: pd.DataFrame, low: float, high: float) -> pd.DataFrame:
    """Model units back to prices."""
    out = guesses.rename(columns={"date": "as_of", "close": "base_price"})
    out["predicted_price"] = out["base_price"] * np.exp(out["guess"] * out["scale"])
    out["low"] = out["base_price"] * np.exp((out["guess"] + low) * out["scale"])
    out["high"] = out["base_price"] * np.exp((out["guess"] + high) * out["scale"])
    return out


def train(candles: DataFrame, horizon: int) -> str:
    data = features.with_spark(candles, horizon).where("target IS NOT NULL").cache()
    try:
        dates = sorted(r["date"] for r in data.select("date").distinct().collect())
        if len(dates) < MIN_DATES:
            raise RuntimeError(f"Training needs {MIN_DATES} days of features, but only {len(dates)} are available")
        windows = _windows(dates)

        def test(algorithm, first: str, last: str) -> pd.DataFrame:
            model = _fit(algorithm, data.where(F.col("target_date") < first))
            return _guess(model, data.where(F.col("date").between(first, last)))

        algorithms = _algorithms()
        choosing = {name: pd.concat([test(a, *w) for w in windows[:2]]) for name, a in algorithms.items()}
        errors = {name: float((g["target"] - g["guess"]).abs().mean()) for name, g in choosing.items()}
        best = min(errors, key=errors.get)
        misses = choosing[best]["target"] - choosing[best]["guess"]
        low, high = (float(misses.quantile(q)) for q in RANGE)

        final = _prices(test(algorithms[best], *windows[2]), low, high)
        final["actual_date"] = final["target_date"]
        final["actual_price"] = final["base_price"] * np.exp(final["target"] * final["scale"])
        metrics = {"range": [low, high], "choosing_error": errors, "test_days": list(windows[2]),
                   "training_rows": data.count(), "test": forecasts.score(final, horizon)}

        version = f"h{horizon}-{datetime.now(UTC):%Y%m%dT%H%M%S}"
        folder = _folder(version)
        _fit(algorithms[best], data).write().overwrite().save(str(folder))
    finally:
        data.unpersist()

    with database.connect() as db:
        old = [r["version"] for r in db.execute("SELECT version FROM models WHERE horizon=? AND active=1", (horizon,))]
        db.execute("UPDATE models SET active = 0 WHERE horizon = ?", (horizon,))
        db.execute("INSERT INTO models VALUES (?,?,?,?,?,?,1)",
                   (version, horizon, best, database.now(), dates[-1], json.dumps(metrics)))
        db.execute("DELETE FROM predictions WHERE kind = 'backtest' AND horizon = ?", (horizon,))
        _save(db, final, "backtest", horizon, version)
    for name in old:
        shutil.rmtree(_folder(name), ignore_errors=True)
    return version


def predict(candles: DataFrame, horizon: int, today: date | None = None) -> int:
    """Forecast from each symbol's newest finished day. A forecast already made for that day is kept as it was."""
    active = _active(horizon)
    if not active:
        raise RuntimeError(f"No trained model for {horizon} day(s). Run 'mi pipeline train' first.")
    low, high = json.loads(active["metrics"])["range"]
    oldest = ((today or date.today()) - timedelta(days=7)).isoformat()
    newest = candles.groupBy("symbol").agg(F.max("date").alias("date"))
    rows = (features.with_spark(candles, horizon).join(newest, ["symbol", "date"])
            .where(F.col("date") >= oldest))  # a symbol whose data stopped gets no forecast
    model = PipelineModel.load(str(_folder(active["version"])))
    ready = _prices(_guess(model, rows), low, high)
    ready["actual_date"] = ready["actual_price"] = None
    with database.connect() as db:
        return _save(db, ready, "live", horizon, active["version"])


def _save(db, frame: pd.DataFrame, kind: str, horizon: int, version: str) -> int:
    now = database.now()
    # rowcount, not total_changes: that one also counts what the triggers in engine/database.py do.
    return db.executemany(
        """INSERT OR IGNORE INTO predictions (symbol, kind, horizon, as_of, base_price, predicted_price, low, high,
             model_version, created_at, actual_date, actual_price, checked_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [(r.symbol, kind, horizon, r.as_of, r.base_price, r.predicted_price, r.low, r.high, version, now,
          r.actual_date, r.actual_price, now if kind == "backtest" else None) for r in frame.itertuples()]).rowcount


def _folder(version: str):
    return config.data_dir() / "models" / version


def _active(horizon: int) -> dict | None:
    found = database.rows("SELECT * FROM models WHERE horizon = ? AND active = 1", (horizon,))
    return found[0] if found and _folder(found[0]["version"]).exists() else None


def needs_training(horizon: int) -> str | None:
    """Why this horizon should be retrained now, or None."""
    active = _active(horizon)
    if not active:
        return "no model yet"
    age = datetime.now(UTC) - datetime.fromisoformat(active["trained_at"])
    if age.days >= RETRAIN_AFTER_DAYS:
        return f"model is {age.days} days old"
    # Judge only this model's own live results; an older model's mistakes are not its fault.
    own = pd.DataFrame(database.rows("SELECT * FROM predictions WHERE kind='live' AND actual_date IS NOT NULL "
                                     "AND model_version = ?", (active["version"],)))
    if forecasts.score(own, horizon)["verdict"].startswith("Worse"):
        return "live forecasts are worse than assuming no change"
    return None
