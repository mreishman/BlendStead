"""``blendstead-worker`` command."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from blendstead_core.client import FarmClient

from .agent import AuthError, WorkerAgent
from .config import WorkerConfig


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="blendstead-worker")
    parser.add_argument("--coordinator", help="coordinator URL (or BLENDSTEAD_URL); found on the LAN by mDNS if omitted")
    parser.add_argument("--token", help="farm token (or BLENDSTEAD_TOKEN)")
    parser.add_argument("--name", help="display name (default: hostname)")
    parser.add_argument("--state-dir", type=Path, help="where the worker keeps its id and cache")
    parser.add_argument(
        "--blender-dir", type=Path,
        help="where Blender builds are kept (or BLENDSTEAD_BLENDER_DIR; default: the BlendStead data folder)",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not args.verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per heartbeat otherwise
    config = WorkerConfig.load(args.coordinator, args.token, args.name, args.state_dir, args.blender_dir)
    with FarmClient(config.coordinator_url, config.token) as client:
        agent = WorkerAgent(config, client)
        try:
            agent.run_forever()
        except AuthError as exc:
            logging.getLogger("blendstead.worker").error("%s", exc)
            sys.exit(2)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
