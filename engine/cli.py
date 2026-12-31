"""The `mi` command."""

import argparse
import getpass
import json
import os
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import textwrap
from datetime import date
from pathlib import Path

from engine import autostart, config, database


def main() -> None:
    parser = argparse.ArgumentParser(prog="mi", description="Market Intelligence")
    parser.add_argument("--demo", action="store_true", help="use made-up data; no network needed")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("start", help="open the screens, and run the API and the daily worker with them")
    commands.add_parser("app", help="open only the screens")
    serve = commands.add_parser("api", help="start the API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    commands.add_parser("worker", help="keep prices, news and forecasts up to date")
    fetch = commands.add_parser("download", help="fetch whatever is missing or old: prices, company reports, news")
    fetch.add_argument("--top", type=int, choices=database.TOPS, help="follow the Nifty 50, 100 or 500 from now on")
    commands.add_parser("lists", help="update the Nifty 50, 100 and 500 lists from NSE")
    refresh = commands.add_parser("refresh", help="fetch the latest price of everything, even if up to date")
    refresh.add_argument("symbols", nargs="*", help="default: everything")
    pipeline = commands.add_parser("pipeline", help="run the Spark model job")
    pipeline.add_argument("step", nargs="?", default="all", choices=["all", "check", "train", "predict"])
    telegram = commands.add_parser("telegram", help="send alerts and briefs to Telegram")
    telegram.add_argument("switch", choices=["on", "off", "test"])
    zerodha = commands.add_parser("zerodha", help="load your holdings from Zerodha")
    zerodha.add_argument("switch", choices=["on", "off"])
    commands.add_parser("backup", help="save your trades, alerts and choices to a file")
    restore = commands.add_parser("restore", help="bring them back from a backup file")
    restore.add_argument("file")
    auto = commands.add_parser("autostart", help="start the worker by itself when you sign in to this computer")
    auto.add_argument("switch", choices=["on", "off", "status"])
    commands.add_parser("check", help="try every part of the setup and say what to fix")
    commands.add_parser("connect", help="show how to connect Claude to this system")
    args = parser.parse_args()

    if args.demo:
        os.environ["MI_MODE"] = "demo"
    if config.is_demo():
        from demo import seed
        seed.load()

    if args.command == "app":
        sys.exit(_app())
    elif args.command == "start":
        sys.exit(_start())
    elif args.command == "api":
        if args.host not in ("127.0.0.1", "localhost", "::1") and not config.api_key():
            sys.exit("Set MI_API_KEY before opening the API to other computers. It can show your portfolio.")
        import uvicorn
        uvicorn.run("api.main:app", host=args.host, port=args.port)
    elif args.command == "worker":
        from worker import main as worker
        worker.main()
    elif args.command == "download":
        _download(args.top)
    elif args.command == "lists":
        _lists()
    elif args.command == "refresh":
        from engine import download
        from sources import news
        symbols = [database.instrument(s)["symbol"] for s in args.symbols] or None
        with database.job("prices") as notes:
            notes += download.prices(symbols, everything=True, progress=_progress)
        new, failures = news.refresh()
        print(f"Prices refreshed. {new} new headlines and filings.")
        for line in [*notes, *failures]:
            print("  Problem:", line)
    elif args.command == "telegram":
        _telegram(args.switch)
    elif args.command == "zerodha":
        _zerodha(args.switch)
    elif args.command == "backup":
        from engine import backup
        problems = backup.save()
        made = backup.saved()
        print(f"Saved: {made[0]}" if made and made[0].stem.endswith(str(date.today())) else "Nothing to back up yet.")
        for line in problems:
            print("  Problem:", line)
    elif args.command == "restore":
        _restore(args.file)
    elif args.command == "autostart":
        _autostart(args.switch)
    elif args.command == "check":
        sys.exit(_check())
    elif args.command == "connect":
        _connect()
    elif args.command == "pipeline":
        from pipeline import run
        sys.argv = ["mi pipeline", args.step]
        run.main()


def _app() -> int:
    return subprocess.call([sys.executable, "-m", "streamlit", "run", str(config.ROOT / "app" / "Home.py")],
                           cwd=config.ROOT)


def _start() -> int:
    """The app in front, the API and worker behind it. They stop when the app stops."""
    behind = {"api": [sys.executable, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", "8000"]}
    if not config.is_demo():  # made-up prices need no downloads
        if autostart.worker_runs():
            print("The worker already runs by itself, so it is not started again.")
        else:
            behind["worker"] = [sys.executable, "-m", "worker.main"]
    with socket.socket() as test:
        if test.connect_ex(("127.0.0.1", 8000)) == 0:
            print("Something already uses port 8000, so the API is not started again.")
            del behind["api"]
    running = []
    try:
        for name, command in behind.items():
            with open(config.data_dir() / f"{name}.log", "w", encoding="utf-8") as log:
                running.append(subprocess.Popen(command, cwd=config.ROOT, stdout=log, stderr=log))
        print(f"Started: app, {', '.join(behind)}. Press Ctrl+C to stop. Their logs are in {config.data_dir()}.")
        return _app()
    except KeyboardInterrupt:
        return 0
    finally:
        for process in running:
            process.terminate()
        for process in running:
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()


def _progress(what: str, done: int, total: int) -> None:
    print(f"\r{what}: {done} of {total}", end="\n" if done == total else "", flush=True)


def _download(top: int | None) -> None:
    from engine import download
    from sources import news
    if top:
        database.set_top(top)
    print(f"Following the Nifty {database.top()}, US stocks, crypto and anything you own. "
          "You can stop with Ctrl+C and carry on later.")
    try:
        with database.job("prices") as notes:
            notes += download.run(_progress)
            print("News and filings...")
            new, failures = news.refresh()
    except KeyboardInterrupt:
        sys.exit("\nStopped. Run mi download again to carry on.")
    print(f"Done. {new} new headlines and filings. Next: mi pipeline (forecasts) or mi app (screens).")
    for line in [*notes, *failures]:
        print("  Problem:", line)


def _lists() -> None:
    from sources import nse
    try:
        changed = nse.update()
    except nse.SourceError as e:
        sys.exit(str(e))
    print(f"Lists updated. Joined: {', '.join(changed['joined']) or 'none'}. "
          f"Left: {', '.join(changed['left']) or 'none'}.")


def _restore(file: str) -> None:
    from engine import backup
    words = lambda h: f"{h['trades']} trades, {h['alerts']} alerts, {h['watched']} watched stocks"  # noqa: E731
    try:
        content = Path(file).expanduser().read_bytes()
        found = backup.read(content)
        print(f"In this backup, made at {found['made_at']}: {words(found['holds'])}\n"
              f"In the app now: {words(backup.now())}\nThis replaces what is in the app now. A copy is saved first.")
        if input("Type yes to go on: ").strip().lower() != "yes":
            sys.exit("Stopped. Nothing was changed.")
        done = backup.restore(content)
    except (OSError, backup.BackupError) as e:
        sys.exit(str(e))
    print("Restored." + (f" What was there before is in {done['saved_first']}" if done["saved_first"] else ""))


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


def _autostart(switch: str) -> None:
    try:
        if switch == "status":
            print(autostart.status()[1])
        elif switch == "off":
            print("Automatic start is off, and its worker has stopped." if autostart.off() else "It was not on.")
        else:
            print("Starting the worker. This can take a minute.")
            note = autostart.on()
            print("Done. The worker runs now, and starts whenever you sign in. Alerts and results arrive while this "
                  f"computer is on and awake.\nIts log: {autostart.log()}\nTo undo all of this: mi autostart off")
            if note:
                print(note)
    except (autostart.AutostartError, OSError) as e:
        sys.exit(f"{e}.")


def _check() -> int:
    """Prints each part. The result is 1 if something needs fixing, so that scripts can use it."""
    from engine import setup_check
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # some Windows terminals lack letters
    print("Trying every part. A test pop-up appears, and the local AI can take a few minutes if it is on.")
    words = {setup_check.OK: "OK", setup_check.OFF: "off", setup_check.DOWN: "down", setup_check.FIX: "FIX"}
    found, group = [], None
    for c in setup_check.run():
        if c.group != group:
            print(f"\n{c.group}")
            group = c.group
        width = min(shutil.get_terminal_size().columns, 110)
        fill = lambda first, text, width=width: textwrap.fill(  # noqa: E731
            text, width, initial_indent=first, subsequent_indent=" " * 9, break_long_words=False,
            break_on_hyphens=False)
        print(fill(f"  {words[c.state]:<4} ", f"{c.name}: {c.text}"))
        if c.fix:
            print(fill("       > ", c.fix), flush=True)
        found.append(c)
    print(f"\n{setup_check.summary(found)}")
    if os.name == "nt":
        print(config.POWERSHELL)
    return int(setup_check.offline(found) or any(c.state == setup_check.FIX for c in found))


def _connect() -> None:
    from connector.setup import server as details
    server = details()
    print("Claude Desktop: Settings > Developer > Edit Config, add this, then restart Claude:\n")
    print(json.dumps({"mcpServers": {"market-intelligence": server}}, indent=2))
    print("\nClaude Code: run this\n")
    print("claude mcp add-json --scope user market-intelligence " + shlex.quote(json.dumps(server)))
    print("\nYour portfolio is not shared. To let Claude read it too, add \"MI_MCP_PORTFOLIO\": \"1\" to env.\n"
          "What Claude reads leaves this computer.")


if __name__ == "__main__":
    main()
