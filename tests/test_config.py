from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DASHBOARD_DOCS_ENABLED", raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)

    assert Settings().docs_enabled is False


def test_settings_load_dotenv_from_model_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DASHBOARD_DOCS_ENABLED", raising=False)

    with TemporaryDirectory(prefix="dashboard-test-") as directory:
        dotenv = Path(directory) / ".env"
        dotenv.write_text("DASHBOARD_DOCS_ENABLED=true\n", encoding="utf-8")
        monkeypatch.setitem(Settings.model_config, "env_file", dotenv)

        assert Settings().docs_enabled is True


def test_environment_overrides_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    with TemporaryDirectory(prefix="dashboard-test-") as directory:
        dotenv = Path(directory) / ".env"
        dotenv.write_text("DASHBOARD_DOCS_ENABLED=true\n", encoding="utf-8")
        monkeypatch.setitem(Settings.model_config, "env_file", dotenv)
        monkeypatch.delenv("DASHBOARD_DOCS_ENABLED", raising=False)
        assert Settings().docs_enabled is True

        monkeypatch.setenv("DASHBOARD_DOCS_ENABLED", "false")
        assert Settings().docs_enabled is False


def test_invalid_setting_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    invalid_value = "invalid-test-flag"
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("DASHBOARD_DOCS_ENABLED", invalid_value)

    with pytest.raises(ValidationError) as error:
        Settings()

    assert error.value.errors(include_input=False)[0]["loc"] == ("docs_enabled",)
    assert invalid_value not in str(error.value)
