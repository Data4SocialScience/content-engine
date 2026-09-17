"""
scripts/whisper_smoke_test.py
Smoke test for OpenAI Whisper captions provider.
Usage: uv run python scripts/whisper_smoke_test.py
"""
from openai import OpenAI

from orchestrator.provider_config import load_provider_config


def main() -> None:
    cfg = load_provider_config("caption_generation")
    if not cfg.get("api_key"):
        raise SystemExit(
            "No caption-generation API key is configured; paid smoke test not run."
        )
    client = OpenAI(api_key=cfg["api_key"])

    audio_path = "fixtures/stubs/synthetic_voice_test_5s.wav"
    print(f"Testing Whisper API with: {audio_path}")
    with open(audio_path, "rb") as audio_file:
        transcript = client.audio.transcriptions.create(
            model="whisper-1",
            file=audio_file,
            response_format="verbose_json",
            timestamp_granularities=["word"],
        )

    words = getattr(transcript, "words", [])
    print(f"Words returned: {len(words)}")
    for word in words:
        print(f"  {word.word} [{word.start:.2f}s - {word.end:.2f}s]")
    print("Smoke test passed!")


if __name__ == "__main__":
    main()
