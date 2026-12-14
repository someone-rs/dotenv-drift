"""dotenv-drift: catch drift between your .env and .env.example."""

from .core import (
    Entry,
    Finding,
    ParsedEnv,
    check,
    generate_example,
    infer_type,
    is_placeholder,
    is_secret_key,
    parse_env,
)

__version__ = "1.0.0"

__all__ = [
    "Entry",
    "Finding",
    "ParsedEnv",
    "check",
    "generate_example",
    "infer_type",
    "is_placeholder",
    "is_secret_key",
    "parse_env",
    "__version__",
]
