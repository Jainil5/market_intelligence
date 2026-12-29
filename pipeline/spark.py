"""Starts Spark on this computer and hands it the price history."""

import os
import shutil
import sys
from datetime import UTC, datetime, timedelta

import pandas as pd
from pyspark.sql import DataFrame, SparkSession

from engine import config, database, market


def session() -> SparkSession:
    # Spark's Python workers must use this interpreter and find our packages.
    os.environ["PYSPARK_PYTHON"] = os.environ["PYSPARK_DRIVER_PYTHON"] = sys.executable
    os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [str(config.ROOT), os.environ.get("PYTHONPATH")]))
    spark = (
        SparkSession.builder.master(os.environ.get("MI_SPARK_MASTER", "local[*]")).appName("market-intelligence")
        .config("spark.driver.memory", os.environ.get("MI_SPARK_MEMORY", "2g"))
        .config("spark.driver.bindAddress", "127.0.0.1").config("spark.driver.host", "127.0.0.1")
        .config("spark.ui.enabled", "false").config("spark.ui.showConsoleProgress", "false")
        .config("spark.sql.shuffle.partitions", "8")
        .config("spark.sql.warehouse.dir", str(config.data_dir() / "spark-warehouse"))
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")
    return spark


def load_candles(spark: SparkSession) -> DataFrame:
    """Copy candles out of SQLite into Parquet, one folder per market, and read them with Spark."""
    # The Nifty 50 can go back further than the rest, to compare it with old trades.
    first = datetime.now(UTC).date() - timedelta(days=market.HISTORY_DAYS + 30)
    with database.connect() as db:
        data = pd.read_sql_query("SELECT i.market, c.symbol, c.date, c.open, c.high, c.low, c.close, c.volume "
                                 "FROM candles c JOIN tracked i USING (symbol) WHERE c.date >= ? "
                                 "ORDER BY c.symbol, c.date", db, params=(first.isoformat(),))
    if data.empty:
        raise RuntimeError("No prices saved yet. Run 'mi download' first (or 'mi --demo download' for demo data).")
    folder = config.data_dir() / "candles.parquet"
    shutil.rmtree(folder, ignore_errors=True)
    data.to_parquet(folder, partition_cols=["market"], index=False)
    return spark.read.parquet(str(folder))
