import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from dotenv_drift import check, generate_example, parse_env
from dotenv_drift.cli import main


def codes(findings):
    return [(f.severity, f.code, f.key) for f in findings]


# --- parser ---------------------------------------------------------------

def test_parse_basic_and_export_and_spaces():
    env = parse_env("A=1\nexport B = two\n# comment\n\nC=\n")
    assert env.values == {"A": "1", "B": "two", "C": ""}
    assert env.issues == []


def test_parse_quotes_and_inline_comments():
    env = parse_env(
        "A='single # not comment'\n"
        'B="double \\n line"\n'
        "C=unquoted # trailing comment\n"
        "D=value#kept\n"
    )
    assert env.values["A"] == "single # not comment"
    assert env.values["B"] == "double \n line"
    assert env.values["C"] == "unquoted"
    assert env.values["D"] == "value#kept"
    assert env.by_key["C"].comment == "trailing comment"


def test_parse_multiline_quoted():
    env = parse_env('KEY="line1\nline2"\nNEXT=ok\n')
    assert env.values["KEY"] == "line1\nline2"
    assert env.values["NEXT"] == "ok"


def test_parse_unterminated_quote_is_error_not_exception():
    env = parse_env('KEY="oops\n')
    assert ("error", "syntax", "KEY") in codes(env.issues)


def test_parse_duplicate_and_syntax_and_invalid_key():
    env = parse_env("A=1\nA=2\nnot a line\n9BAD=x\n")
    found = codes(env.issues)
    assert ("error", "duplicate", "A") in found
    assert ("error", "syntax", None) in found
    assert ("error", "invalid-key", "9BAD") in found
    assert env.values["A"] == "2"  # last wins


def test_parse_bom_and_crlf():
    env = parse_env("\ufeffA=1\r\nB=2\r\n")
    assert env.values == {"A": "1", "B": "2"}


def test_annotations_inline_and_preceding():
    env = parse_env("PORT=8080 # type:port\n# optional\nSENTRY_DSN=\n")
    assert env.by_key["PORT"].type_hint == "port"
    assert env.by_key["SENTRY_DSN"].optional is True


# --- check ----------------------------------------------------------------

EXAMPLE = """\
DATABASE_URL=postgres://localhost:5432/app
PORT=8080
DEBUG=false
API_KEY=your-api-key-here
# optional
SENTRY_DSN=
"""


def test_clean_env_passes():
    env = parse_env(
        "DATABASE_URL=postgres://db.internal:5432/app\n"
        "PORT=3000\nDEBUG=true\nAPI_KEY=real-value-here\n"
    )
    assert check(env, parse_env(EXAMPLE)) == []


def test_missing_empty_placeholder_extra():
    env = parse_env("PORT=\nDEBUG=false\nAPI_KEY=your-api-key-here\nEXTRA_KEY=1\n")
    found = codes(check(env, parse_env(EXAMPLE)))
    assert ("error", "missing", "DATABASE_URL") in found
    assert ("error", "empty", "PORT") in found
    assert ("error", "placeholder", "API_KEY") in found
    assert ("warning", "extra", "EXTRA_KEY") in found
    # optional + missing is fine
    assert all(key != "SENTRY_DSN" for _, _, key in found)


def test_strict_makes_extra_an_error():
    env = parse_env("A=1\nB=2\n")
    found = check(env, parse_env("A=\n"), strict=True)
    assert ("error", "extra", "B") in codes(found)


def test_type_mismatch_inferred():
    env = parse_env(
        "DATABASE_URL=not a url\nPORT=eighty\nDEBUG=maybe\nAPI_KEY=real\n"
    )
    found = codes(check(env, parse_env(EXAMPLE)))
    assert ("error", "type-mismatch", "DATABASE_URL") in found
    assert ("error", "type-mismatch", "PORT") in found
    assert ("error", "type-mismatch", "DEBUG") in found


def test_port_range_checked():
    env = parse_env("PORT=99999\n")
    found = check(env, parse_env("PORT=8080\n"))
    assert ("error", "type-mismatch", "PORT") in codes(found)


def test_type_annotation_overrides_inference():
    example = parse_env("LIMIT= # type:int\nCONFIG= # type:json\n")
    env = parse_env('LIMIT=many\nCONFIG={"a": 1}\n')
    found = codes(check(env, example))
    assert ("error", "type-mismatch", "LIMIT") in found
    assert all(key != "CONFIG" for _, _, key in found)


def test_secret_copied_from_example_is_placeholder_but_default_is_not():
    example = parse_env("SESSION_SECRET=dev-secret-value\nPORT=8080\n")
    env = parse_env("SESSION_SECRET=dev-secret-value\nPORT=8080\n")
    found = codes(check(env, example))
    assert ("error", "placeholder", "SESSION_SECRET") in found
    assert all(key != "PORT" for _, _, key in found)


def test_values_never_appear_in_messages():
    secret = "super-secret-real-value-123"
    env = parse_env(f"API_KEY={secret}\nPORT={secret}\n")
    findings = check(env, parse_env("API_KEY=your-key\nPORT=8080\n"))
    assert findings  # PORT type mismatch
    assert all(secret not in f.message for f in findings)


def test_allow_extra_empty_and_ignore():
    env = parse_env("A=\nLOCAL_ONLY=1\nAWS_REGION=eu\n")
    findings = check(
        env, parse_env("A=\n"),
        allow_empty=["A"], allow_extra=["LOCAL_ONLY"], ignore=["AWS_*"],
    )
    assert findings == []


def test_lowercase_and_unresolved_reference_warnings():
    env = parse_env("lower=1\nURL=https://${MISSING_HOST}/x\nOK=${lower}\n")
    found = codes(check(env, parse_env("lower=\nURL=\nOK=\n")))
    assert ("warning", "lowercase-key", "lower") in found
    assert ("warning", "unresolved-reference", "URL") in found
    assert ("warning", "unresolved-reference", "OK") not in found


def test_single_quoted_reference_not_expanded():
    env = parse_env("A='${NOT_A_REF}'\n")
    assert check(env, parse_env("A=\n")) == []


def test_example_syntax_errors_reported():
    findings = check(parse_env("A=1\n"), parse_env("A=\nbroken line\n"))
    assert any(f.code == "syntax" and "example" in f.message for f in findings)


# --- generate -------------------------------------------------------------

def test_generate_redacts_and_annotates():
    out = generate_example(
        "# App config\nPORT=3000\nDEBUG=true\nAPI_KEY=real-secret\n"
        "DATABASE_URL=postgres://u:p@host/db\n"
    )
    assert "real-secret" not in out
    assert "u:p@host" not in out
    assert "# App config" in out
    assert "PORT= # type:port" in out
    assert "DEBUG= # type:bool" in out
    assert "DATABASE_URL= # type:url" in out
    assert "API_KEY=\n" in out


def test_generate_keep_defaults_never_keeps_secrets():
    out = generate_example(
        "PORT=3000\nDEBUG=true\nAUTH_TOKEN=12345\nNAME=myapp\n",
        keep_defaults=True,
    )
    assert "PORT=3000" in out
    assert "DEBUG=true" in out
    assert "AUTH_TOKEN=\n" in out
    assert "12345" not in out
    assert "NAME=\n" in out  # strings are not kept


def test_generate_dedupes_and_drops_junk_lines():
    out = generate_example("A=1\nA=2\nthis is not env\nB=3\n")
    assert out.count("A=") == 1
    assert "not env" not in out
    assert "B=" in out


def test_generate_multiline_value_collapsed():
    out = generate_example('CERT="-----BEGIN-----\nabc\n-----END-----"\nNEXT=1\n')
    assert "abc" not in out
    assert "CERT=" in out
    assert "NEXT=" in out


# --- CLI ------------------------------------------------------------------

@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / ".env.example").write_text(EXAMPLE)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_cli_clean_exit_0(project, capsys):
    (project / ".env").write_text(
        "DATABASE_URL=postgres://db/app\nPORT=3000\nDEBUG=false\nAPI_KEY=real\n"
    )
    assert main([]) == 0
    assert "no drift" in capsys.readouterr().out


def test_cli_drift_exit_1_and_json(project, capsys):
    (project / ".env").write_text("PORT=nope\n")
    assert main(["--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["summary"]["errors"] >= 3
    found = {f["code"] for f in payload["files"][0]["findings"]}
    assert {"missing", "type-mismatch"} <= found


def test_cli_missing_example_exit_2(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("A=1\n")
    assert main([]) == 2
    assert "generate" in capsys.readouterr().err


def test_cli_multiple_env_files(project, capsys):
    (project / ".env").write_text(
        "DATABASE_URL=postgres://db/app\nPORT=3000\nDEBUG=false\nAPI_KEY=real\n"
    )
    (project / ".env.production").write_text("PORT=80\n")
    assert main([".env", ".env.production"]) == 1
    out = capsys.readouterr().out
    assert ".env.production" in out


def test_cli_generate_refuses_overwrite(project, capsys):
    (project / ".env").write_text("A=secret-value\n")
    assert main(["generate", ".env", "-o", ".env.example"]) == 2
    assert main(["generate", ".env", "-o", ".env.example", "--force"]) == 0
    assert "secret-value" not in (project / ".env.example").read_text()


def test_cli_fail_on_warning(project):
    (project / ".env").write_text(
        "DATABASE_URL=postgres://db/app\nPORT=3000\nDEBUG=false\n"
        "API_KEY=real\nEXTRA=1\n"
    )
    assert main([]) == 0
    assert main(["--fail-on-warning"]) == 1


def test_cli_subprocess_end_to_end(project):
    (project / ".env").write_text("PORT=3000\n")
    src = Path(__file__).resolve().parent.parent / "src"
    env = {**os.environ, "PYTHONPATH": str(src)}
    result = subprocess.run(
        [sys.executable, "-m", "dotenv_drift"],
        capture_output=True, text=True, cwd=project, env=env,
    )
    assert result.returncode == 1
    assert "DATABASE_URL" in result.stdout
