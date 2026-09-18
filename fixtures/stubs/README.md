# Stub media fixtures

`synthetic_voice_test_5s.wav` is deterministic, non-human, speech-like audio
used only by the offline S20 stub. It exists to exercise the real duration,
sample-rate, loudness, mux, and caption paths without a provider call.

`silent_5s.wav` is intentionally retained as a negative validation fixture.
It must not be used as successful S20 output.
