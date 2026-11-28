from __future__ import annotations

import argparse
from collections.abc import Sequence

from .config import load_config
from .runner import run_effector_action_policy


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unified multi-effector Forge Action/Query policy node"
    )
    parser.add_argument(
        "--config",
        required=True,
        help="Path to the effectors YAML declaring endpoint_id and effectors",
    )
    args = parser.parse_args(argv)
    return run_effector_action_policy(load_config(args.config))


if __name__ == "__main__":
    raise SystemExit(main())
