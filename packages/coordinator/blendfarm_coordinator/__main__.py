"""``blendfarm-coordinator`` command."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .app import create_app
from .config import TOKEN_FILE, Settings


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="blendfarm-coordinator")
    parser.add_argument("--host", help="interface to listen on (default 0.0.0.0)")
    parser.add_argument("--port", type=int, help="port (default 8420)")
    parser.add_argument("--data-dir", type=Path, help="where the database and files live")
    parser.add_argument(
        "--show-token", action="store_true", help="print the token and exit"
    )
    args = parser.parse_args(argv)

    settings = Settings.load(data_dir=args.data_dir, host=args.host, port=args.port)
    if args.show_token:
        print(settings.token)
        return

    print(f"BlendFarm coordinator on http://{settings.host}:{settings.port}")
    print(f"Data folder: {settings.data_dir}")
    print(f"Token file:  {settings.data_dir / TOKEN_FILE}  (or run with --show-token)")
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
