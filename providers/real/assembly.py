"""
providers/real/assembly.py
S60 Assembly Provider.
Fetches real S20 audio and S40 video artifacts from the envelope,
muxes them via ffmpeg into a single output file, burns in S50 captions,
measures duration via ffprobe, and stores the result as the master
video artifact. Required inputs and caption rendering fail explicitly;
there is no fixture substitution in this production validator path.
"""
import json
import os
import subprocess
import tempfile
from pathlib import Path

from contracts.common.envelope import StageEnvelopeV1, StageOutputV1
from contracts.stages.idea_request import Modality
from contracts.stages.s60_assembly import MasterVideoV1
from orchestrator.storage import get_artifact, put_artifact

def _measure_duration(video_bytes: bytes) -> float:
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(video_bytes)
        tmp_path = f.name
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_streams", "-show_format", tmp_path],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"ffprobe failed while measuring assembled video: {result.stderr.strip()}"
            )
        data = json.loads(result.stdout)
        duration_values = [
            stream.get("duration") for stream in data.get("streams", [])
            if stream.get("duration") is not None
        ]
        if data.get("format", {}).get("duration") is not None:
            duration_values.append(data["format"]["duration"])
        for value in duration_values:
            try:
                duration = float(value)
            except (TypeError, ValueError):
                continue
            if duration > 0:
                return duration
        raise RuntimeError("ffprobe returned no positive duration for assembled video")
    finally:
        os.unlink(tmp_path)


def _has_audio_stream(video_bytes: bytes) -> bool:
    """Return True if the video bytes already contain an audio stream."""
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(video_bytes)
        tmp_path = f.name
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_streams", tmp_path],
            capture_output=True, text=True, timeout=10
        )
        data = json.loads(result.stdout)
        return any(s.get("codec_type") == "audio" for s in data.get("streams", []))
    except Exception:
        return False
    finally:
        os.unlink(tmp_path)


def _mux(audio_bytes: bytes, video_bytes: bytes) -> bytes:
    """Mux audio + video into one mp4 via ffmpeg. Returns muxed bytes."""
    with tempfile.TemporaryDirectory() as tmp:
        audio_path = os.path.join(tmp, "audio.wav")
        video_path = os.path.join(tmp, "video.mp4")
        out_path = os.path.join(tmp, "output.mp4")

        with open(audio_path, "wb") as f:
            f.write(audio_bytes)
        with open(video_path, "wb") as f:
            f.write(video_bytes)

        result = subprocess.run(
            [
                "ffmpeg", "-y",
                "-i", video_path,
                "-i", audio_path,
                "-c:v", "copy",
                "-c:a", "aac",
                "-shortest",
                out_path,
            ],
            capture_output=True, timeout=60
        )
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {result.stderr.decode()}")

        with open(out_path, "rb") as f:
            return f.read()


def _words_to_srt(words: list[dict]) -> str:
    """Group word-level timestamps into short SRT caption lines (~6 words each)."""
    def fmt_ts(seconds: float) -> str:
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = int(seconds % 60)
        ms = int((seconds - int(seconds)) * 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    lines = []
    chunk_size = 6
    idx = 1
    for i in range(0, len(words), chunk_size):
        chunk = words[i:i + chunk_size]
        if not chunk:
            continue
        start = chunk[0]["start"]
        end = chunk[-1]["end"]
        text = " ".join(w["text"] for w in chunk)
        lines.append(f"{idx}\n{fmt_ts(start)} --> {fmt_ts(end)}\n{text}\n")
        idx += 1
    return "\n".join(lines)


def _burn_captions(video_bytes: bytes, words: list[dict]) -> bytes:
    """Burn word-level captions into the video via ffmpeg's subtitles filter.
    Re-encodes the video stream (required by the subtitles filter — can't
    be combined with -c:v copy), audio stream is passed through untouched."""
    if not words:
        raise ValueError("S60 requires at least one validated caption word")

    srt_content = _words_to_srt(words)

    with tempfile.TemporaryDirectory() as tmp:
        video_path = Path(tmp) / "input.mp4"
        srt_path = Path(tmp) / "captions.srt"
        out_path = Path(tmp) / "burned.mp4"

        video_path.write_bytes(video_bytes)
        srt_path.write_text(srt_content, encoding="utf-8")

        result = subprocess.run(
            [
                "ffmpeg", "-y",
                "-i", video_path.name,
                "-vf", f"subtitles=filename={srt_path.name}",
                "-c:a", "copy",
                out_path.name,
            ],
            cwd=tmp,
            capture_output=True, timeout=60
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"ffmpeg caption burn-in failed: {result.stderr.decode(errors='replace')}"
            )

        if not out_path.exists() or out_path.stat().st_size == 0:
            raise RuntimeError("ffmpeg caption burn-in produced no output")
        return out_path.read_bytes()


class AssemblyProvider:
    """S60 assembly using required S20, S40, and S50 artifacts."""
    capability: str = "assembly"

    def run(self, envelope: StageEnvelopeV1, run_id: str) -> StageOutputV1:
        # Find audio (S20), video (S40), and captions (S50) artifacts
        audio_ref = None
        sync_video_ref = None
        caption_ref = None
        for ref in envelope.artifact_refs:
            if ref.mime_type and ref.mime_type.startswith("audio/") and audio_ref is None:
                audio_ref = ref
            if ref.mime_type and ref.mime_type.startswith("video/"):
                if ref.artifact_id.startswith("sync_") and sync_video_ref is None:
                    sync_video_ref = ref
            if ref.mime_type == "application/json" and "captions" in ref.artifact_id and caption_ref is None:
                caption_ref = ref

        if audio_ref is None:
            raise ValueError("S60 assembly requires the S20 audio artifact")
        if sync_video_ref is None:
            raise ValueError("S60 assembly requires the S40 synchronized video artifact")
        if caption_ref is None:
            raise ValueError("S60 assembly requires the S50 captions artifact")

        audio_bytes = get_artifact(audio_ref)
        video_bytes = get_artifact(sync_video_ref)
        if not _has_audio_stream(video_bytes):
            video_bytes = _mux(audio_bytes, video_bytes)

        try:
            captions_data = json.loads(get_artifact(caption_ref))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("S50 captions artifact is not valid UTF-8 JSON") from exc
        if not isinstance(captions_data, dict):
            raise ValueError("S50 captions artifact must contain a JSON object")
        video_bytes = _burn_captions(video_bytes, captions_data.get("words", []))

        artifact = put_artifact(
            data=video_bytes,
            artifact_id=f"master_video_{run_id}",
            mime_type="video/mp4",
        )

        duration = _measure_duration(video_bytes)

        master_video = MasterVideoV1(
            run_id=run_id,
            modality=Modality.AVATAR,
            video_artifact=artifact,
            scene_count=3,
            duration_seconds=duration,
        )

        return StageOutputV1(
            payload=master_video.model_dump(mode="json"),
            metadata={
                "stub": False,
                "provider": "assembly_provider",
                "scene_count": master_video.scene_count,
                "duration_seconds": master_video.duration_seconds,
            },
            artifact_refs=[artifact],
        )

# --- S60 exit validator logic. Wrapped as a StageValidator and registered
# in orchestrator/stage_executor.py (STAGE_VALIDATORS["S60"]). ----

def _has_video_stream(video_bytes: bytes) -> bool:
    """Return True if the video bytes contain a video stream."""
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(video_bytes)
        tmp_path = f.name
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_streams", tmp_path],
            capture_output=True, text=True, timeout=10
        )
        data = json.loads(result.stdout)
        return any(s.get("codec_type") == "video" for s in data.get("streams", []))
    except Exception:
        return False
    finally:
        os.unlink(tmp_path)


def validate_assembly(
    video_bytes: bytes,
    expected_audio_duration: float | None = None,
    tolerance: float = 2.0,
) -> tuple[bool, list[str]]:
    """Checks: encode succeeded (non-empty, valid), duration in expected
    range vs S20 audio, both audio+video streams present. Returns
    (passed, failure_reasons)."""
    failures: list[str] = []

    if not video_bytes:
        return False, ["assembled video is empty (failed encode)"]

    if not _has_video_stream(video_bytes):
        failures.append("no video stream present in assembled output")
    if not _has_audio_stream(video_bytes):
        failures.append("no audio stream present in assembled output")

    try:
        duration = _measure_duration(video_bytes)
    except Exception as exc:
        failures.append(f"assembled video duration could not be measured: {exc}")
    else:
        if expected_audio_duration is not None:
            diff = abs(duration - expected_audio_duration)
            if diff > tolerance:
                failures.append(
                    f"assembled duration {duration:.2f}s differs from expected "
                    f"audio duration {expected_audio_duration:.2f}s by {diff:.2f}s "
                    f"(tolerance {tolerance}s)"
                )

    return len(failures) == 0, failures
