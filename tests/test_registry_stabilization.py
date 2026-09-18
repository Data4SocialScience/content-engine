import ast
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from orchestrator import registry
from orchestrator.provider_config import ProviderConfigurationError
from providers.real.did_avatar import DIDAvatarProvider
from providers.stub.stub_avatar import StubAvatarProvider


ROOT = Path(__file__).resolve().parent.parent
ALL_STUBS = {capability: "stub" for capability in registry.catalog()}
PROVIDER_API_KEY_ENV_VARS = (
    "SCRIPT_GENERATION_API_KEY",
    "VOICE_SYNTHESIS_API_KEY",
    "AVATAR_RENDER_API_KEY",
    "CAPTION_GENERATION_API_KEY",
)


@pytest.fixture(autouse=True)
def clean_registry():
    registry.clear()
    yield
    registry.clear()


@pytest.fixture
def isolated_provider_config(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVIDER_CONFIG_DIR", str(tmp_path))
    for variable in PROVIDER_API_KEY_ENV_VARS:
        monkeypatch.delenv(variable, raising=False)
    return tmp_path


def _copy_placeholder_examples(destination: Path) -> None:
    for example in (ROOT / "configs" / "providers").glob("*.yaml.example"):
        shutil.copyfile(example, destination / example.name.removesuffix(".example"))


def test_all_stub_run_ignores_unused_placeholder_provider_files(
    isolated_provider_config,
):
    _copy_placeholder_examples(isolated_provider_config)

    resolved = registry.register_from_run_config(ALL_STUBS)

    assert resolved == ALL_STUBS


def test_explicit_stub_never_constructs_real_provider_or_calls_network(
    isolated_provider_config,
):
    (isolated_provider_config / "avatar_render.yaml").write_text(
        yaml.safe_dump(
            {
                "api_key": "YOUR_API_KEY_HERE",
                "base_url": "https://api.d-id.com",
            }
        ),
        encoding="utf-8",
    )

    with (
        patch.object(
            DIDAvatarProvider,
            "__init__",
            side_effect=AssertionError("real provider must not be constructed"),
        ) as real_init,
        patch("requests.sessions.Session.request") as request,
    ):
        resolved = registry.register_from_run_config({"avatar_render": "stub"})

    assert resolved["avatar_render"] == "stub"
    assert isinstance(registry.get("avatar_render"), StubAvatarProvider)
    real_init.assert_not_called()
    request.assert_not_called()


@pytest.mark.parametrize(
    ("config", "error_type", "message"),
    [
        (
            {"base_url": "https://api.d-id.com"},
            ValueError,
            "D-ID API key is missing",
        ),
        (
            {
                "api_key": "YOUR_API_KEY_HERE",
                "base_url": "https://api.d-id.com",
            },
            ProviderConfigurationError,
            "Invalid api_key",
        ),
    ],
)
def test_explicit_did_with_invalid_credentials_fails_before_network(
    isolated_provider_config,
    config,
    error_type,
    message,
):
    (isolated_provider_config / "avatar_render.yaml").write_text(
        yaml.safe_dump(config),
        encoding="utf-8",
    )

    with patch("requests.sessions.Session.request") as request:
        with pytest.raises(error_type, match=message):
            registry.register_from_run_config({"avatar_render": "did"})
    request.assert_not_called()


def test_automatic_selection_rejects_placeholder_credential_without_network(
    isolated_provider_config,
):
    (isolated_provider_config / "avatar_render.yaml").write_text(
        yaml.safe_dump({"api_key": "YOUR_API_KEY_HERE"}),
        encoding="utf-8",
    )

    with patch("requests.sessions.Session.request") as request:
        with pytest.raises(ProviderConfigurationError, match="Invalid api_key"):
            registry.register_from_run_config()
    request.assert_not_called()


def test_automatic_selection_without_credentials_uses_documented_stubs(
    isolated_provider_config,
):
    resolved = registry.register_from_run_config()

    assert set(resolved.values()) == {"stub"}


def test_catalogue_preserves_avatar_and_media_sync_options():
    catalogue = registry.catalog()

    assert set(catalogue["avatar_render"]) == {
        "stub",
        "did",
        "faceless_mixed_media",
    }
    assert set(catalogue["media_sync"]) == {"stub", "narration_conform"}


def test_provider_catalogue_source_literal_has_no_duplicate_capabilities():
    source = (ROOT / "orchestrator" / "registry.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    catalogue_assignment = next(
        node
        for node in module.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "_PROVIDER_CATALOG"
    )
    assert isinstance(catalogue_assignment.value, ast.Dict)
    capability_keys = [
        key.value
        for key in catalogue_assignment.value.keys
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    ]

    assert len(capability_keys) == len(set(capability_keys))
    assert set(capability_keys) == set(registry.catalog())
