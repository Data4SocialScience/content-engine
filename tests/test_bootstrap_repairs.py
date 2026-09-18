import asyncio
import time
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from pydantic import ValidationError

from cli import _wait_for_g80
from contracts.common.envelope import (
    ArtifactRefV1,
    ProviderDescriptorV1,
    StageEnvelopeV1,
    StageOutputV1,
)
from contracts.stages.g80_approval import HumanApprovalV1
from orchestrator.provider_config import ProviderConfigurationError
from orchestrator.registry import register_from_run_config
from orchestrator.media_prerequisites import MediaPrerequisiteError, require_media_tools
from orchestrator.stage_executor import _validate_qc_stage
from providers.real.assembly import AssemblyProvider, _burn_captions
from providers.real.elevenlabs_voice import validate_voice

ROOT = Path(__file__).resolve().parent.parent


def _artifact(artifact_id: str, mime_type: str, hash_character: str) -> ArtifactRefV1:
    return ArtifactRefV1(
        artifact_id=artifact_id,
        path=f"s3://bucket/artifacts/{artifact_id}",
        hash=hash_character * 64,
        mime_type=mime_type,
    )


def _assembly_envelope(refs: list[ArtifactRefV1]) -> StageEnvelopeV1:
    return StageEnvelopeV1(
        stage_id="S60",
        attempt=1,
        input_hash="a" * 64,
        artifact_refs=refs,
        provider=ProviderDescriptorV1(
            provider="assembly",
            model="stub",
            version="0.1.0",
            capability="assembly",
        ),
    )


def test_all_yaml_and_yaml_examples_parse_as_mappings():
    candidates = (
        set(ROOT.rglob("*.yaml"))
        | set(ROOT.rglob("*.yml"))
        | set(ROOT.rglob("*.yaml.example"))
        | set(ROOT.rglob("*.yml.example"))
    )
    paths = sorted(
        path for path in candidates if not {".git", ".venv"}.intersection(path.parts)
    )
    assert paths
    for path in paths:
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict), f"{path.relative_to(ROOT)} must be a YAML mapping"


def test_missing_media_tools_fail_with_windows_path_instructions():
    with patch("orchestrator.media_prerequisites.shutil.which", return_value=None):
        with pytest.raises(MediaPrerequisiteError) as exc_info:
            require_media_tools()

    message = str(exc_info.value)
    assert "ffmpeg, ffprobe" in message
    assert "PATH" in message
    assert "winget install --id Gyan.FFmpeg -e" in message
    assert "does not bundle FFmpeg binaries" in message


@pytest.mark.parametrize(
    "placeholder",
    ["", "YOUR API KEY HERE", "YOUR_OPENAI_API_KEY_HERE", "0" * 64, "<api-key>"],
)
def test_placeholder_provider_credentials_fail_before_network(
    tmp_path, monkeypatch, placeholder
):
    config_path = tmp_path / "avatar_render.yaml"
    config_path.write_text(
        yaml.safe_dump({"api_key": placeholder, "base_url": "https://api.d-id.com"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("PROVIDER_CONFIG_DIR", str(tmp_path))

    with patch("requests.sessions.Session.request") as request:
        with pytest.raises(ProviderConfigurationError, match="Invalid api_key"):
            register_from_run_config()
        request.assert_not_called()


def test_missing_provider_credentials_still_select_offline_stubs(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVIDER_CONFIG_DIR", str(tmp_path))
    resolved = register_from_run_config()
    assert set(resolved.values()) == {"stub"}


def test_zero_hash_cannot_be_used_for_approval():
    with pytest.raises(ValidationError, match="all-zero placeholder"):
        HumanApprovalV1(
            reviewer_id="test",
            decision="approved",
            master_video_hash="0" * 64,
        )


def test_silent_fixture_fails_and_synthetic_voice_fixture_passes():
    silent = (ROOT / "fixtures" / "stubs" / "silent_5s.wav").read_bytes()
    synthetic = (
        ROOT / "fixtures" / "stubs" / "synthetic_voice_test_5s.wav"
    ).read_bytes()

    silent_passed, silent_failures = validate_voice(silent, mime_type="audio/wav")
    synthetic_passed, synthetic_failures = validate_voice(
        synthetic, mime_type="audio/wav"
    )

    assert silent_passed is False
    assert any("effectively silent" in failure for failure in silent_failures)
    assert synthetic_passed is True, synthetic_failures


def test_assembly_never_substitutes_black_video_for_missing_s40():
    provider = AssemblyProvider()
    audio_ref = _artifact("voice_run", "audio/wav", "a")
    caption_ref = _artifact("captions_run", "application/json", "b")

    with patch("providers.real.assembly.get_artifact") as get_artifact:
        with pytest.raises(ValueError, match="S40 synchronized video"):
            provider.run(_assembly_envelope([audio_ref, caption_ref]), "run")
        get_artifact.assert_not_called()


def test_caption_burn_failure_is_not_swallowed():
    provider = AssemblyProvider()
    audio_ref = _artifact("voice_run", "audio/wav", "a")
    video_ref = _artifact("sync_run", "video/mp4", "b")
    caption_ref = _artifact("captions_run", "application/json", "c")

    def artifact_bytes(ref: ArtifactRefV1) -> bytes:
        if ref == caption_ref:
            return b'{"words": [{"text": "test", "start": 0.0, "end": 1.0}]}'
        return b"media"

    with (
        patch("providers.real.assembly.get_artifact", side_effect=artifact_bytes),
        patch("providers.real.assembly._has_audio_stream", return_value=True),
        patch("providers.real.assembly._burn_captions", side_effect=RuntimeError("caption failed")),
        patch("providers.real.assembly.put_artifact") as put_artifact,
    ):
        with pytest.raises(RuntimeError, match="caption failed"):
            provider.run(
                _assembly_envelope([audio_ref, video_ref, caption_ref]), "run"
            )
        put_artifact.assert_not_called()


def test_windows_safe_caption_burn_produces_new_video():
    source = (ROOT / "fixtures" / "stubs" / "black_5s.mp4").read_bytes()
    burned = _burn_captions(
        source,
        [
            {"text": "Offline", "start": 0.1, "end": 1.0},
            {"text": "test", "start": 1.1, "end": 2.0},
        ],
    )
    assert burned
    assert burned != source


class _FailedHandle:
    async def result(self):
        await asyncio.sleep(0)
        raise RuntimeError("synthetic terminal failure")


class _FailedClient:
    def get_workflow_handle(self, workflow_id):
        return _FailedHandle()


class _EmptyCursor:
    def execute(self, query, params):
        return None

    def fetchall(self):
        return []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _EmptyConnection:
    def cursor(self):
        return _EmptyCursor()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_g80_wait_stops_promptly_when_workflow_fails():
    started = time.monotonic()
    with patch("cli.get_connection", return_value=_EmptyConnection()):
        with pytest.raises(RuntimeError, match="failed before G80"):
            asyncio.run(
                _wait_for_g80(
                    _FailedClient(),
                    "failed-workflow",
                    "failed-run",
                    timeout=10,
                )
            )
    assert time.monotonic() - started < 2.0


def test_offline_qc_explicitly_disables_paid_subjective_judge():
    output = StageOutputV1(
        payload={"metrics": {"has_video_stream": 1.0}},
        metadata={"passed": True, "offline_synthetic": True},
        artifact_refs=[],
    )
    envelope = StageEnvelopeV1(
        stage_id="S70",
        attempt=1,
        input_hash="a" * 64,
        artifact_refs=[],
        provider=ProviderDescriptorV1(
            provider="quality_control",
            model="stub",
            version="0.1.0",
            capability="quality_control",
        ),
    )
    with patch("providers.real.qc_model_judge.judge_video_quality") as judge:
        report = _validate_qc_stage(output, "S70", envelope)
    assert report.passed is True
    judge.assert_not_called()
