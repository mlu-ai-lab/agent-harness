"""F2.2 command interface (#438, ADR 0232)."""

import argparse
from pathlib import Path


def install(root: Path, label_prefix: str) -> None:
    raise NotImplementedError("#438 Mac mini deployment")


def uninstall(root: Path, label_prefix: str) -> None:
    raise NotImplementedError("#438 Mac mini deployment")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "uninstall"))
    parser.add_argument("root", type=Path)
    parser.add_argument("label_prefix")
    args = parser.parse_args()
    {"install": install, "uninstall": uninstall}[args.action](
        args.root, args.label_prefix
    )


if __name__ == "__main__":
    main()
