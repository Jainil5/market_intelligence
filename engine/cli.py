"""The `mi` command."""

import argparse
import os
import subprocess
import sys

from engine import config, database


def main() -> None:
    parser = argparse.ArgumentParser(prog="mi", description="Market Intelligence")
    parser.add_argument("--demo", action="store_true", help="use made-up data; no network needed")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("app", help="open the screens")
    serve = commands.add_parser("api", help="start the API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    commands.add_parser("worker", help="keep prices, news and forecasts up to date")
    refresh = commands.add_parser("refresh", help="fetch prices and news now")
    refresh.add_argument("symbols", nargs="*", help="default: everything")
    pipeline = commands.add_parser("pipeline", help="run the Spark model job")
    pipeline.add_argument("step", nargs="?", default="all", choices=["all", "check", "train", "predict"])
    args = parser.parse_args()

    if args.demo:
        os.environ["MI_MODE"] = "demo"
    if config.is_demo():
        from demo import seed
        seed.load()

    if args.command == "app":
        sys.exit(subprocess.call([sys.executable, "-m", "streamlit", "run", str(config.ROOT / "app" / "Home.py")],
                                 cwd=config.ROOT))
    elif args.command == "api":
        if args.host not in ("127.0.0.1", "localhost", "::1") and not config.api_key():
            sys.exit("Set MI_API_KEY before opening the API to other computers. It can show your portfolio.")
        import uvicorn
        uvicorn.run("api.main:app", host=args.host, port=args.port)
    elif args.command == "worker":
        from worker import main as worker
        worker.main()
    elif args.command == "refresh":
        from engine import market
        from sources import news
        symbols = [database.instrument(s)["symbol"] for s in args.symbols] or None
        with database.job("prices") as notes:
            notes += market.refresh_many(symbols)
        new, failures = news.refresh()
        print(f"Prices refreshed. {new} new headlines and filings.")
        for line in [*notes, *failures]:
            print("  Problem:", line)
    elif args.command == "pipeline":
        from pipeline import run
        sys.argv = ["mi pipeline", args.step]
        run.main()


if __name__ == "__main__":
    main()
