import sounddevice as sd
from faster_whisper import WhisperModel

SAMPLE_RATE = 16000
DURATION = 4

print("Speak now for 4 seconds, Admin...")
audio = sd.rec(int(DURATION * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1, dtype="float32")
sd.wait()
print("Transcribing on CPU (int8)...")

model = WhisperModel("small.en", device="cpu", compute_type="int8")
segments, _ = model.transcribe(audio.flatten(), beam_size=1)
text = " ".join(seg.text.strip() for seg in segments)
print("Heard:", text)
