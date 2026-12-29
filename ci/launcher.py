"""One frozen application with four sibling command names."""
import multiprocessing
import sys
from pathlib import Path


def dispatch(command):
    if command == "blendstead-coordinator":
        from blendstead_coordinator.__main__ import main
    elif command == "blendstead-worker":
        from blendstead_worker.__main__ import main
    elif command == "blendstead-mcp":
        from blendstead_mcp.server import main
    elif command == "blendstead":
        from blendstead_cli.main import main
    else:
        raise SystemExit(f"Unknown BlendStead command: {command}")
    main()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    dispatch(Path(sys.executable).stem)
