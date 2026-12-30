"""Exercise actual ListenThread using synthetic PCM instead of opening a microphone."""
from pathlib import Path
import json
import sys
import threading
import time
import wave
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PySide6.QtCore import QCoreApplication
import sounddevice as sd
from app import ListenThread

app = QCoreApplication([])
root = Path(__file__).resolve().parent
with wave.open(str(root / "she_go.wav"), "rb") as f:
    assert f.getframerate() == 16000
    pcm = f.readframes(f.getnframes()) + b"\x00" * 64000

calls = {"open": 0, "close": 0}
class SyntheticInput:
    def __init__(self, callback, samplerate, blocksize, **kwargs):
        assert samplerate == 16000, samplerate
        self.callback, self.blocksize, self.done = callback, blocksize, threading.Event()
    def __enter__(self):
        calls["open"] += 1
        def feed():
            for i in range(0, len(pcm), self.blocksize * 2):
                if self.done.is_set():
                    break
                data = pcm[i:i+self.blocksize*2]
                self.callback(data, len(data)//2, None, SimpleNamespace(input_overflow=False))
                time.sleep(0.015)
        self.thread = threading.Thread(target=feed)
        self.thread.start()
        return self
    def __exit__(self, *args):
        self.done.set()
        self.thread.join(timeout=2)
        assert not self.thread.is_alive()
        calls["close"] += 1

results, errors, opened, volume = [], [], [], []
with patch.object(sd, "RawInputStream", SyntheticInput):
    worker=ListenThread(sd.default.device[0])
    worker.phrase.connect(results.append)
    worker.failure.connect(errors.append)
    worker.opened.connect(opened.append)
    worker.volume.connect(volume.append)
    worker.run()
    assert not errors, errors
    assert results == ["she go to school every day"], results
    assert calls == {"open": 1, "close": 1} and worker.stop_event.is_set() and opened and max(volume) > 0 and volume[-1] == 0
    early=ListenThread(sd.default.device[0])
    early.stop()
    early.run()
    assert calls == {"open": 1, "close": 1}, calls

(root/"ListenFixture.json").write_text(json.dumps({"pass":True,"mode":"synthetic PCM injected at actual callback; no physical microphone stream",
                                                "recognized":results[0],"streams":calls,"early_stop_no_stream":True,"audio_level_detected":True},indent=2))
