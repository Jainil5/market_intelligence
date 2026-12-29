"""The `mi` command."""

import argparse
import getpass
import json
import os
import secrets
import shlex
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
    telegram = commands.add_parser("telegram", help="send alerts and briefs to Telegram")
    telegram.add_argument("switch", choices=["on", "off", "test"])
    zerodha = commands.add_parser("zerodha", help="load your holdings from Zerodha")
    zerodha.add_argument("switch", choices=["on", "off"])
    commands.add_parser("connect", help="show how to connect Claude to this system")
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
    elif args.command == "telegram":
        _telegram(args.switch)
    elif args.command == "zerodha":
        _zerodha(args.switch)
    elif args.command == "connect":
        _connect()
    elif args.command == "pipeline":
        from pipeline import run
        sys.argv = ["mi pipeline", args.step]
        run.main()


def _telegram(switch: str) -> None:
    from engine import notify
    if config.is_demo():
        sys.exit("Telegram is not used in demo mode.")
    try:
        if switch == "off":
            notify.telegram_off()
            print("Telegram is off and the token is removed.")
        elif switch == "test":
            if not (chat := notify.telegram_chat()):
                sys.exit("Telegram is off. Run: mi telegram on")
            notify.send_telegram("Test message from Market Intelligence.", chat)
            print("Sent.")
        else:
            code = f"mi-{secrets.token_hex(3)}"
            print("This sends your alerts and briefs, including your portfolio value, to Telegram's servers.\n"
                  "1. In Telegram, message @BotFather, send /newbot and copy the token it gives you.\n"
                  f"2. Open your new bot and send it this code: {code}")
            token = getpass.getpass("3. Paste the token here (it stays hidden), or press Enter to stop: ").strip()
            if not token:
                sys.exit("Stopped. Nothing was changed.")
            print(f"Connected to {notify.telegram_on(token, code)}. Try it with: mi telegram test")
    except notify.TelegramError as e:
        sys.exit(str(e))


def _zerodha(switch: str) -> None:
    from brokers import zerodha
    if config.is_demo():
        sys.exit("Zerodha is not used in demo mode.")
    try:
        if switch == "off":
            zerodha.turn_off()
            print("Your Zerodha keys are removed. Holdings already loaded stay in your portfolio.")
            return
        print("1. Sign up at https://developers.kite.trade and create an app of the free Personal type.\n"
              f"2. As its redirect URL, enter exactly: {zerodha.REDIRECT}\n"
              "3. Copy the API key and API secret. They are kept in this computer's password store.")
        key = input("API key, or press Enter to stop: ").strip()
        secret = getpass.getpass("API secret (it stays hidden): ").strip() if key else ""
        if not secret:
            sys.exit("Stopped. Nothing was changed.")
        zerodha.turn_on(key, secret)
        print("Saved. Now run mi app, open Portfolio and choose Load from Zerodha.")
    except zerodha.ZerodhaError as e:
        sys.exit(str(e))


def _connect() -> None:
    server = {"command": sys.executable, "args": ["-m", "connector.main"], "env": {"MI_MODE": config.mode()}}
    if folder := os.environ.get("MI_DATA_DIR"):
        server["env"]["MI_DATA_DIR"] = os.path.abspath(folder)
    print("Claude Desktop: Settings > Developer > Edit Config, add this, then restart Claude:\n")
    print(json.dumps({"mcpServers": {"market-intelligence": server}}, indent=2))
    print("\nClaude Code: run this\n")
    print("claude mcp add-json --scope user market-intelligence " + shlex.quote(json.dumps(server)))
    print("\nYour portfolio is not shared. To let Claude read it too, add \"MI_MCP_PORTFOLIO\": \"1\" to env.\n"
          "What Claude reads leaves this computer.")


if __name__ == "__main__":
    main()
