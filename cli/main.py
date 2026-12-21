"""Main entrypoint for the Fast BLF Converter headless AI analysis CLI."""
from __future__ import annotations

import argparse
import sys
from typing import Sequence

from cli.cmd_inspect import run_inspect
from cli.schema import (
    DEFAULT_INSPECT_LIMIT,
    ERR_BAD_ARGS,
    ERR_INTERNAL,
    CliError,
    dumps_compact,
)


def _add_common_source_args(parser: argparse.ArgumentParser, *, dbc_required: bool = False) -> None:
    parser.add_argument(
        "--blf",
        action="append",
        required=True,
        metavar="PATH",
        help="Path to BLF/MDF/DAT log file (repeatable).",
    )
    parser.add_argument(
        "--dbc",
        action="append",
        required=dbc_required,
        default=[],
        metavar="[CH:]PATH",
        help="DBC file binding, e.g. 1:bus.dbc or bus.dbc (default channel 1; repeatable).",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Pretty-print JSON output (default is compact single-line JSON).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fast-blf-cli",
        description="Headless, low-token CAN/BLF/INCA analysis CLI for AI Agents and automation.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser(
        "inspect",
        help="Inspect log metadata, channels, frame counts, and DBC signals/units/enums.",
    )
    _add_common_source_args(p_inspect, dbc_required=False)
    p_inspect.add_argument(
        "--keyword",
        default="",
        help="Filter signals (case-insensitive, unordered tokens, fuzzy, and * / ? wildcards).",
    )
    p_inspect.add_argument(
        "--only-active",
        action="store_true",
        help="Only return signals belonging to messages with observed frames > 0.",
    )
    p_inspect.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_INSPECT_LIMIT,
        help=f"Maximum signals to return (default {DEFAULT_INSPECT_LIMIT}).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code or 0)

    cmd = getattr(args, "command", None)
    pretty = bool(getattr(args, "pretty", False))
    try:
        if cmd == "inspect":
            payload = run_inspect(
                blf_paths=args.blf,
                dbc_specs=args.dbc,
                keyword=args.keyword,
                only_active=args.only_active,
                limit=args.limit,
            )
        else:
            raise CliError(ERR_BAD_ARGS, f"Unknown command: {cmd}")
        sys.stdout.write(dumps_compact(payload, pretty=pretty) + "\n")
        return 0
    except CliError as exc:
        sys.stdout.write(dumps_compact(exc.to_payload(command=cmd), pretty=pretty) + "\n")
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001
        err = CliError(ERR_INTERNAL, str(exc))
        sys.stdout.write(dumps_compact(err.to_payload(command=cmd), pretty=pretty) + "\n")
        return err.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
