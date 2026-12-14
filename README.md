# dotenv-drift

[![tests](https://github.com/someone-rs/dotenv-drift/actions/workflows/tests.yml/badge.svg)](https://github.com/someone-rs/dotenv-drift/actions/workflows/tests.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**Catch drift between your `.env` and `.env.example` — before it becomes a
3 a.m. "works on my machine".**

Every project with a `.env.example` eventually drifts: a key gets added to
the example but never to production, a placeholder like `your-api-key-here`
ships as-is, `PORT=eighty` sneaks in. `dotenv-drift` compares the two files
and reports exactly what's wrong — **without ever printing a value**, so the
output is safe for CI logs and GitHub issues.

```console
$ dotenv-drift demo/.env --example demo/.env.example
error   [missing] line 6 SESSION_SECRET is in the example but missing from your env file
error   [placeholder] line 4 API_KEY still holds a placeholder/example value, not a real one
error   [type-mismatch] line 2 PORT should be a port number (1-65535) (per the example), but the value is not
warning [extra] line 5 LEGACY_FLAG is in your env file but not in the example (typo, or the example needs updating)

3 error(s), 1 warning(s) — demo/.env vs demo/.env.example
```

Exit code is `1` when there are errors, so it drops straight into CI or a
pre-commit hook.

## Install

```bash
pip install dotenv-drift
# or, from source:
pip install git+https://github.com/someone-rs/dotenv-drift
```

Python 3.9+, zero dependencies.

## Usage

```bash
dotenv-drift                      # checks ./.env against ./.env.example
dotenv-drift .env.production      # check a specific file
dotenv-drift .env .env.staging .env.production   # several at once
dotenv-drift --example .env.sample
```

The example file is auto-discovered (`.env.example`, `.env.sample`,
`.env.template`, `example.env` — first one that exists).

### What it catches

| Code | Severity | Meaning |
|---|---|---|
| `missing` | error | key is in the example but not in your env file |
| `empty` | error | key is set but empty |
| `placeholder` | error | value is still `your-…`, `changeme`, `<...>`, or the example's own secret value |
| `type-mismatch` | error | value doesn't match the type implied by the example (see below) |
| `duplicate` | error | key defined twice (last one wins — rarely intended) |
| `syntax` / `invalid-key` | error | line isn't `KEY=value`, or the key isn't a valid name |
| `extra` | warning | key in your env file but not in the example (error with `--strict`) |
| `lowercase-key` | warning | key isn't `UPPER_SNAKE_CASE` |
| `unresolved-reference` | warning | value references `$OTHER` / `${OTHER}` that isn't defined in the file |

### Types are inferred from the example

If the example says `PORT=8080`, `DEBUG=false` and
`DATABASE_URL=postgres://localhost/app`, then your values must be a port
(1–65535), a boolean and a URL respectively. Inferred types: `int`,
`float`, `bool`, `port` (for `PORT` / `*_PORT`), `url`, `email`.

Need something stricter? Annotate the example:

```ini
LIMIT= # type:int
CONFIG= # type:json
ADMIN_EMAIL= # type:email
```

### Optional keys

Mark a key optional in the example and it may be missing or empty:

```ini
# optional
SENTRY_DSN=
```

(The `# optional` also works as a trailing comment on the same line.)

### Flags

```
--strict              extra keys are errors, not warnings
--fail-on-warning     exit 1 on warnings too
--allow-extra KEY     key allowed only in the env file (repeatable)
--allow-empty KEY     key allowed to be empty (repeatable)
--ignore 'AWS_*'      ignore findings for matching keys (repeatable)
--json                machine-readable output
--quiet               only print errors
--no-color            disable colors (NO_COLOR is also honoured)
```

Exit codes: `0` clean, `1` drift found, `2` usage/file error.

## Generate an example from a real .env

No `.env.example` yet? Generate a redacted one — comments, blank lines and
key order are preserved, values are blanked, and a `# type:...` annotation
is added where the shape was recognisable:

```bash
dotenv-drift generate .env -o .env.example
dotenv-drift generate .env --keep-defaults   # keep non-secret bool/int defaults
```

Secret-looking keys (`*_SECRET`, `*_TOKEN`, `*PASSWORD*`, `*API_KEY*`, …)
are **always** blanked, even with `--keep-defaults`. The output file is
never overwritten without `--force`.

## CI example

```yaml
- name: Check env drift
  run: |
    pip install dotenv-drift
    dotenv-drift .env.ci --strict
```

## Library use

```python
from dotenv_drift import parse_env, check, generate_example

findings = check(parse_env(open(".env").read()),
                 parse_env(open(".env.example").read()),
                 strict=True)
for f in findings:
    print(f.severity, f.code, f.key, f.message)
```

## Parsing notes

The parser handles what real dotenv files contain: `export KEY=value`,
single/double quotes (including multiline values and `\n` escapes in double
quotes), inline comments on unquoted values (`A=1 # note`, but `A=a#b` keeps
the `#`), CRLF, and a UTF-8 BOM. Syntax problems are reported as findings,
never raised as exceptions.

## License

MIT © someone-rs
