"""Command-line interface for dotenv-drift."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .core import Finding, check, generate_example, parse_env

_EXAMPLE_CANDIDATES = [".env.example", ".env.sample", ".env.template", "example.env"]


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace")


def _discover_example() -> str | None:
    for candidate in _EXAMPLE_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


class _Style:
    def __init__(self, enabled: bool):
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text

    def error(self, text: str) -> str:
        return self._wrap("31;1", text)

    def warning(self, text: str) -> str:
        return self._wrap("33;1", text)

    def ok(self, text: str) -> str:
        return self._wrap("32;1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dotenv-drift",
        description=(
            "Catch drift between your .env and .env.example: missing keys, "
            "empty values, leftover placeholders, wrong types. "
            "Values are never printed."
        ),
    )
    parser.add_argument("--version", action="version",
                        version=f"dotenv-drift {__version__}")
    sub = parser.add_subparsers(dest="command")

    check_p = sub.add_parser(
        "check", help="check env file(s) against the example (default)")
    _add_check_args(check_p)

    gen_p = sub.add_parser(
        "generate", help="generate a redacted .env.example from a real .env")
    gen_p.add_argument("env", nargs="?", default=".env",
                       help="env file to read (default: .env)")
    gen_p.add_argument("-o", "--output",
                       help="write here instead of stdout (e.g. .env.example)")
    gen_p.add_argument("--keep-defaults", action="store_true",
                       help="keep non-secret bool/int/float values as defaults")
    gen_p.add_argument("--force", action="store_true",
                       help="overwrite the output file if it exists")
    return parser


def _add_check_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("env", nargs="*", metavar="ENV",
                        help="env file(s) to check (default: .env)")
    parser.add_argument("--example", metavar="PATH",
                        help="example file (default: .env.example / .env.sample / "
                             ".env.template, whichever exists)")
    parser.add_argument("--strict", action="store_true",
                        help="treat extra keys (not in the example) as errors")
    parser.add_argument("--fail-on-warning", action="store_true",
                        help="exit 1 if there are warnings, not just errors")
    parser.add_argument("--allow-extra", action="append", default=[], metavar="KEY",
                        help="key allowed to exist only in the env file (repeatable)")
    parser.add_argument("--allow-empty", action="append", default=[], metavar="KEY",
                        help="key allowed to be empty (repeatable)")
    parser.add_argument("--ignore", action="append", default=[], metavar="GLOB",
                        help="ignore findings for keys matching this glob, "
                             "e.g. 'AWS_*' (repeatable)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--quiet", action="store_true",
                        help="only print errors (and the summary)")
    parser.add_argument("--no-color", action="store_true", help="disable colors")


def _run_check(args: argparse.Namespace) -> int:
    env_paths = args.env or [".env"]
    example_path = args.example or _discover_example()
    if example_path is None:
        print("dotenv-drift: no example file found "
              "(.env.example / .env.sample / .env.template). "
              "Create one with: dotenv-drift generate .env -o .env.example",
              file=sys.stderr)
        return 2
    for path in [example_path, *env_paths]:
        if not Path(path).is_file():
            print(f"dotenv-drift: file not found: {path}", file=sys.stderr)
            return 2

    example = parse_env(_read(example_path))
    style = _Style(
        sys.stdout.isatty() and not args.no_color and "NO_COLOR" not in os.environ
    )

    results = []
    total_errors = total_warnings = 0
    for env_path in env_paths:
        env = parse_env(_read(env_path))
        findings = check(
            env, example, strict=args.strict,
            allow_extra=args.allow_extra, allow_empty=args.allow_empty,
            ignore=args.ignore,
        )
        for finding in findings:
            finding.source = env_path
        errors = sum(1 for f in findings if f.severity == "error")
        warnings = len(findings) - errors
        total_errors += errors
        total_warnings += warnings
        results.append({
            "env": env_path, "example": example_path,
            "findings": findings, "errors": errors, "warnings": warnings,
        })

    if args.json:
        payload = {
            "ok": total_errors == 0 and not (args.fail_on_warning and total_warnings),
            "summary": {"errors": total_errors, "warnings": total_warnings},
            "files": [
                {
                    "env": r["env"], "example": r["example"],
                    "errors": r["errors"], "warnings": r["warnings"],
                    "findings": [f.to_dict() for f in r["findings"]],
                }
                for r in results
            ],
        }
        print(json.dumps(payload, indent=2))
    else:
        for r in results:
            shown = [f for f in r["findings"]
                     if not args.quiet or f.severity == "error"]
            if len(results) > 1 and shown:
                print(style.dim(f"== {r['env']} (vs {r['example']})"))
            for finding in shown:
                label = (style.error("error  ") if finding.severity == "error"
                         else style.warning("warning"))
                where = f" {style.dim('line ' + str(finding.line))}" if finding.line else ""
                print(f"{label} [{finding.code}]{where} {finding.message}")
        if total_errors == 0 and total_warnings == 0:
            if not args.quiet:
                names = ", ".join(env_paths)
                print(style.ok(f"✓ no drift: {names} matches {example_path}"))
        else:
            print(f"\n{total_errors} error(s), {total_warnings} warning(s) "
                  f"— {', '.join(env_paths)} vs {example_path}")

    if total_errors or (args.fail_on_warning and total_warnings):
        return 1
    return 0


def _run_generate(args: argparse.Namespace) -> int:
    if not Path(args.env).is_file():
        print(f"dotenv-drift: file not found: {args.env}", file=sys.stderr)
        return 2
    output = generate_example(_read(args.env), keep_defaults=args.keep_defaults)
    if not args.output:
        sys.stdout.write(output)
        return 0
    out_path = Path(args.output)
    if out_path.exists() and not args.force:
        print(f"dotenv-drift: {args.output} already exists "
              "(use --force to overwrite)", file=sys.stderr)
        return 2
    out_path.write_text(output, encoding="utf-8")
    keys = sum(1 for line in output.splitlines()
               if line and not line.startswith("#") and "=" in line)
    print(f"wrote {args.output} ({keys} keys, values redacted)", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Bare `dotenv-drift [.env ...] [flags]` means `check`.
    if not argv or argv[0] not in ("check", "generate", "-h", "--help", "--version"):
        argv = ["check", *argv]
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "generate":
        return _run_generate(args)
    return _run_check(args)


if __name__ == "__main__":
    raise SystemExit(main())
