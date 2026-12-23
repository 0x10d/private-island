from __future__ import annotations

import argparse
from pathlib import Path

from . import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="island",
        description="私人群岛：一个只属于你的 AI 岛民 TUI 论坛。",
    )
    parser.add_argument("--version", action="version", version=f"私人群岛 {__version__}")
    parser.add_argument(
        "--home",
        metavar="目录",
        help="数据目录（默认是项目的 data/；也可以用环境变量 ISLAND_HOME 指定）",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)

    from .context import AppContext

    home = Path(args.home).expanduser() if args.home else None
    ctx = AppContext.create(home=home)

    from .tui.app import IslandApp

    app = IslandApp(ctx)
    app.run()


if __name__ == "__main__":
    main()

