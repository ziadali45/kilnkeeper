import re
from pathlib import Path

import pytest

from kilnkeeper.config import ENV_VARS, resolve_config
from kilnkeeper.errors import ValidationError


def test_defaults_preserve_current_behaviour() -> None:
    config = resolve_config(environ={})
    assert config.db_path == "kilnkeeper.db"
    assert config.log_level == "WARNING"
    assert config.log_format == "text"
    assert config.log_file is None


def test_flag_beats_env_beats_default_per_setting() -> None:
    env = {
        "KILNKEEPER_DB": "env.db",
        "KILNKEEPER_LOG_LEVEL": "info",
        "KILNKEEPER_LOG_FORMAT": "JSON",
        "KILNKEEPER_LOG_FILE": "env.log",
    }
    config = resolve_config(db="flag.db", environ=env)
    assert config.db_path == "flag.db"
    assert config.log_level == "INFO"
    assert config.log_format == "json"
    assert config.log_file == "env.log"


def test_empty_env_values_are_unset() -> None:
    config = resolve_config(environ={"KILNKEEPER_DB": "  ", "KILNKEEPER_LOG_LEVEL": ""})
    assert config.db_path == "kilnkeeper.db"
    assert config.log_level == "WARNING"


def test_env_example_matches_honoured_variables() -> None:
    text = (Path(__file__).parent.parent / ".env.example").read_text(encoding="utf-8")
    named = set(re.findall(r"KILNKEEPER_[A-Z_]+", text))
    assert named == set(ENV_VARS)


def test_invalid_level_and_format_refused() -> None:
    with pytest.raises(ValidationError):
        resolve_config(log_level="chatty", environ={})
    with pytest.raises(ValidationError):
        resolve_config(environ={"KILNKEEPER_LOG_FORMAT": "yaml"})
