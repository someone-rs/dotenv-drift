"""Core parsing and checking for dotenv-drift.

Everything here is stdlib-only and never includes an actual env *value*
in a finding message, so output is safe to paste into CI logs and issues.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

__all__ = [
    "Entry",
    "Finding",
    "ParsedEnv",
    "parse_env",
    "check",
    "generate_example",
    "infer_type",
    "is_placeholder",
    "is_secret_key",
]

_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_INT_RE = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TYPE_HINT_RE = re.compile(r"type\s*[:=]\s*([a-z]+)", re.IGNORECASE)
_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Z_][A-Z0-9_]*)")
_SECRET_KEY_RE = re.compile(
    r"(SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE|CREDENTIAL|AUTH)", re.IGNORECASE
)

_BOOL_VALUES = {"true", "false", "yes", "no", "on", "off", "1", "0"}
_KNOWN_TYPES = {"int", "float", "bool", "url", "port", "email", "json", "string"}

_PLACEHOLDER_RES = [
    re.compile(r"^<[^>]*>$"),
    re.compile(r"^your[-_].*", re.IGNORECASE),
    re.compile(r"^change[-_ ]?me.*", re.IGNORECASE),
    re.compile(r"^replace[-_ ]?me.*", re.IGNORECASE),
    re.compile(r"^insert[-_ ].*", re.IGNORECASE),
    re.compile(r"^x{3,}$", re.IGNORECASE),
    re.compile(r"^\.{3,}$"),
    re.compile(r"^\*+$"),
    re.compile(r"^(todo|placeholder|example|sample|dummy|fake)$", re.IGNORECASE),
    re.compile(r"^sk-(?:your|example|placeholder|xxx).*", re.IGNORECASE),
]


@dataclass
class Entry:
    key: str
    value: str
    line: int
    quote: str | None = None  # "single", "double" or None
    comment: str = ""
    optional: bool = False
    type_hint: str | None = None
    end_line: int = 0


@dataclass
class Finding:
    severity: str  # "error" or "warning"
    code: str
    key: str | None
    message: str
    line: int | None = None
    source: str | None = None  # which file, filled in by the CLI

    def to_dict(self) -> dict:
        return {
            "severity": self.severity,
            "code": self.code,
            "key": self.key,
            "message": self.message,
            "line": self.line,
            "source": self.source,
        }


@dataclass
class ParsedEnv:
    entries: list[Entry] = field(default_factory=list)
    issues: list[Finding] = field(default_factory=list)

    @property
    def values(self) -> dict[str, str]:
        """Key -> value, last definition wins (like dotenv loaders)."""
        return {e.key: e.value for e in self.entries}

    @property
    def by_key(self) -> dict[str, Entry]:
        return {e.key: e for e in self.entries}

    @property
    def keys(self) -> list[str]:
        seen: list[str] = []
        for e in self.entries:
            if e.key not in seen:
                seen.append(e.key)
        return seen


def is_secret_key(key: str) -> bool:
    return bool(_SECRET_KEY_RE.search(key))


def is_placeholder(value: str) -> bool:
    value = value.strip()
    return bool(value) and any(r.match(value) for r in _PLACEHOLDER_RES)


def infer_type(key: str, value: str) -> str | None:
    """Infer an expected type from an example value. None = free-form."""
    value = value.strip()
    if not value or is_placeholder(value):
        return None
    if value.lower() in ("true", "false"):
        return "bool"
    if _INT_RE.match(value):
        if key == "PORT" or key.endswith("_PORT"):
            return "port"
        return "int"
    if _FLOAT_RE.match(value) and ("." in value or "e" in value.lower()):
        return "float"
    parsed = urlparse(value)
    if parsed.scheme and parsed.netloc and "://" in value:
        return "url"
    if _EMAIL_RE.match(value):
        return "email"
    return None


def _valid_for_type(type_name: str, value: str) -> bool:
    value = value.strip()
    if type_name == "string":
        return True
    if type_name == "int":
        return bool(_INT_RE.match(value))
    if type_name == "float":
        return bool(_FLOAT_RE.match(value))
    if type_name == "bool":
        return value.lower() in _BOOL_VALUES
    if type_name == "port":
        return bool(_INT_RE.match(value)) and 1 <= int(value) <= 65535
    if type_name == "url":
        parsed = urlparse(value)
        return bool(parsed.scheme and parsed.netloc)
    if type_name == "email":
        return bool(_EMAIL_RE.match(value))
    if type_name == "json":
        try:
            json.loads(value)
        except (ValueError, TypeError):
            return False
        return True
    return True


_TYPE_DESCR = {
    "int": "an integer",
    "float": "a number",
    "bool": "a boolean (true/false/yes/no/on/off/1/0)",
    "port": "a port number (1-65535)",
    "url": "a URL with scheme and host",
    "email": "an email address",
    "json": "valid JSON",
}


def _annotations(comment_text: str) -> tuple[bool, str | None]:
    optional = bool(re.search(r"\boptional\b", comment_text, re.IGNORECASE))
    type_hint = None
    match = _TYPE_HINT_RE.search(comment_text)
    if match and match.group(1).lower() in _KNOWN_TYPES:
        type_hint = match.group(1).lower()
    return optional, type_hint


def _unescape_double(value: str) -> str:
    out: list[str] = []
    i = 0
    escapes = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "$": "$", "'": "'"}
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_env(text: str) -> ParsedEnv:
    """Parse dotenv text. Syntax problems become findings, never exceptions."""
    parsed = ParsedEnv()
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    pending_comment = ""
    first_seen: dict[str, int] = {}
    i = 0
    while i < len(lines):
        lineno = i + 1
        raw = lines[i]
        i += 1
        stripped = raw.strip()
        if not stripped:
            pending_comment = ""
            continue
        if stripped.startswith("#"):
            pending_comment = (pending_comment + " " + stripped.lstrip("#").strip()).strip()
            continue

        line = stripped
        if line.startswith("export ") or line.startswith("export\t"):
            line = line[len("export"):].lstrip()

        if "=" not in line:
            parsed.issues.append(
                Finding("error", "syntax", None,
                        f"line {lineno}: not a KEY=value line", lineno)
            )
            pending_comment = ""
            continue

        key, _, rest = line.partition("=")
        key = key.strip()
        rest = rest.lstrip()
        if not key:
            parsed.issues.append(
                Finding("error", "syntax", None,
                        f"line {lineno}: empty key before '='", lineno)
            )
            pending_comment = ""
            continue
        if not _KEY_RE.match(key):
            parsed.issues.append(
                Finding("error", "invalid-key", key,
                        f"{key} is not a valid env var name "
                        "(letters, digits and underscores, not starting with a digit)",
                        lineno)
            )

        value, quote, comment = "", None, ""
        if rest[:1] in ("'", '"'):
            q = rest[0]
            quote = "single" if q == "'" else "double"
            body = rest[1:]
            # Consume continuation lines until the closing quote.
            while True:
                end = _find_closing_quote(body, q)
                if end is not None:
                    value = body[:end]
                    tail = body[end + 1:].strip()
                    if tail.startswith("#"):
                        comment = tail.lstrip("#").strip()
                    elif tail:
                        parsed.issues.append(
                            Finding("warning", "trailing-junk", key,
                                    f"{key}: unexpected text after closing quote",
                                    lineno)
                        )
                    break
                if i >= len(lines):
                    parsed.issues.append(
                        Finding("error", "syntax", key,
                                f"{key}: unterminated {quote}-quoted value", lineno)
                    )
                    value = body
                    break
                body = body + "\n" + lines[i]
                i += 1
            if quote == "double":
                value = _unescape_double(value)
        else:
            # Unquoted: an inline comment starts at " #".
            hash_at = rest.find(" #")
            if hash_at != -1:
                comment = rest[hash_at + 2:].strip()
                rest = rest[:hash_at]
            elif rest.startswith("#"):
                comment = rest.lstrip("#").strip()
                rest = ""
            value = rest.strip()

        optional, type_hint = _annotations(pending_comment + " " + comment)
        pending_comment = ""

        if key in first_seen:
            parsed.issues.append(
                Finding("error", "duplicate", key,
                        f"{key} is defined again (first on line {first_seen[key]}); "
                        "the last value wins, which is rarely what you meant",
                        lineno)
            )
        else:
            first_seen[key] = lineno

        parsed.entries.append(
            Entry(key=key, value=value, line=lineno, quote=quote,
                  comment=comment, optional=optional, type_hint=type_hint, end_line=i)
        )
    return parsed


def _find_closing_quote(body: str, quote: str) -> int | None:
    i = 0
    while i < len(body):
        ch = body[i]
        if quote == '"' and ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i
        i += 1
    return None


def check(
    env: ParsedEnv,
    example: ParsedEnv,
    *,
    strict: bool = False,
    allow_extra=(),
    allow_empty=(),
    ignore=(),
) -> list[Finding]:
    """Compare a real env file against its example. Values are never reported."""
    allow_extra = set(allow_extra)
    allow_empty = set(allow_empty)
    ignore = list(ignore)

    def ignored(key: str | None) -> bool:
        return key is not None and any(fnmatch.fnmatch(key, pat) for pat in ignore)

    findings: list[Finding] = []
    for issue in example.issues:
        if not ignored(issue.key):
            findings.append(Finding(issue.severity, issue.code, issue.key,
                                    "example file: " + issue.message, issue.line))
    for issue in env.issues:
        if not ignored(issue.key):
            findings.append(issue)

    env_by_key = env.by_key
    example_by_key = example.by_key

    for key in example.keys:
        if ignored(key):
            continue
        spec = example_by_key[key]
        entry = env_by_key.get(key)
        if entry is None:
            if not spec.optional:
                findings.append(Finding(
                    "error", "missing", key,
                    f"{key} is in the example but missing from your env file",
                    spec.line))
            continue
        if entry.value.strip() == "":
            if not spec.optional and key not in allow_empty:
                findings.append(Finding(
                    "error", "empty", key,
                    f"{key} is set but empty", entry.line))
            continue
        if is_placeholder(entry.value) or (
            is_secret_key(key)
            and spec.value.strip() != ""
            and entry.value == spec.value
        ):
            findings.append(Finding(
                "error", "placeholder", key,
                f"{key} still holds a placeholder/example value, not a real one",
                entry.line))
            continue
        expected = spec.type_hint or infer_type(key, spec.value)
        if expected and not _valid_for_type(expected, entry.value):
            findings.append(Finding(
                "error", "type-mismatch", key,
                f"{key} should be {_TYPE_DESCR.get(expected, expected)} "
                f"(per the example), but the value is not",
                entry.line))

    for key in env.keys:
        if ignored(key):
            continue
        entry = env_by_key[key]
        if key not in example_by_key and key not in allow_extra:
            findings.append(Finding(
                "error" if strict else "warning", "extra", key,
                f"{key} is in your env file but not in the example "
                "(typo, or the example needs updating)",
                entry.line))
        if _KEY_RE.match(key) and key != key.upper():
            findings.append(Finding(
                "warning", "lowercase-key", key,
                f"{key} is not UPPER_SNAKE_CASE; some tools will not see it",
                entry.line))
        if entry.quote != "single":
            for match in _REF_RE.finditer(entry.value):
                ref = match.group(1) or match.group(2)
                if ref not in env_by_key and ref != key:
                    findings.append(Finding(
                        "warning", "unresolved-reference", key,
                        f"{key} references ${ref}, which is not defined in this "
                        "file (fine if your shell/host provides it)",
                        entry.line))
                    break

    order = {"missing": 0, "empty": 1, "placeholder": 2, "type-mismatch": 3,
             "duplicate": 4, "syntax": 5, "invalid-key": 6, "extra": 7}
    findings.sort(key=lambda f: (0 if f.severity == "error" else 1,
                                 order.get(f.code, 9), f.key or ""))
    return findings


def generate_example(text: str, *, keep_defaults: bool = False) -> str:
    """Turn a real .env into a shareable .env.example.

    Comments, blank lines and key order are preserved. Values are blanked;
    with ``keep_defaults`` non-secret bool/int/float values are kept.
    Secret-looking keys are always blanked. An inferred ``# type:...``
    annotation is added when the value had a recognisable shape.
    """
    parsed = parse_env(text)
    by_line = {e.line: e for e in parsed.entries}
    out: list[str] = []
    seen: set[str] = set()
    lines = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    skip_until = 0
    for idx, raw in enumerate(lines, start=1):
        if idx < skip_until:
            continue
        entry = by_line.get(idx)
        if entry is None:
            # Comment, blank, or a syntax-error line: keep comments/blanks,
            # drop anything that could carry a value.
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                out.append(raw.rstrip())
            continue
        # Skip continuation lines of a multiline value.
        if entry.end_line > idx:
            skip_until = entry.end_line + 1
        if entry.key in seen:
            continue
        seen.add(entry.key)

        value = ""
        inferred = infer_type(entry.key, entry.value)
        if keep_defaults and not is_secret_key(entry.key) and inferred in (
            "bool", "int", "float", "port",
        ):
            value = entry.value.strip()
        comment = entry.comment
        if not comment and inferred and not value and not is_secret_key(entry.key):
            comment = f"type:{inferred}"
        line = f"{entry.key}={value}"
        if comment:
            line += f" # {comment}"
        out.append(line)
    # Collapse 3+ blank lines and end with exactly one newline.
    result = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip("\n")
    return result + "\n" if result else ""
