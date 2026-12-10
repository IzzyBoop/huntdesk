"""Run Hunt Desk: python -m huntdesk [--port 8742]"""

from __future__ import annotations

import argparse
import sys

import uvicorn

from huntdesk.app import create_app
from huntdesk.config import DEFAULT_PORT, HOST, load_config
from huntdesk.data_move import DataMoveFailed


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Hunt Desk on this computer.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    try:
        config = load_config()
    except DataMoveFailed as exc:
        sys.exit(str(exc))
    if config.moved_from is not None:
        print(
            f"Your data now lives in {config.data_dir}\n"
            f"Hunt Desk no longer uses {config.moved_from}. Delete it once you're happy "
            "everything is there."
        )
    print(f"Hunt Desk is running at http://{HOST}:{args.port}  (Ctrl+C to stop)")
    uvicorn.run(create_app(config), host=HOST, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
