from __future__ import annotations

import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import http.client
import wave
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
VENDOR = ROOT / "vendor"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def resource(pattern: str) -> Path:
    paths = sorted(p for p in VENDOR.glob(pattern) if p.exists())
    if len(paths) != 1:
        raise RuntimeError(f"Не найден локальный ресурс: {pattern}")
    return paths[0]


def short_path(path: Path) -> str:
    # Короткий путь нужен некоторым Windows native DLL при кириллическом имени пользователя.
    if os.name != "nt":
        return str(path)
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    return buf.value if 0 < n < len(buf) else str(path)


def normalize_speech(text: str) -> str:
    text = " ".join(text.split())
    if not text:
        return ""
    text = re.sub(r"\bi\b", "I", text)
    text = text[0].upper() + text[1:]
    if text[-1] not in ".?!":
        aux = r"(?:do|does|did|can|could|will|would|should|is|are|am|was|were|have|has|had)"
        subject = r"(?:I|you|we|they|he|she|it|there|the|a|an|this|that|my|your|his|her|our|their)"
        if re.match(r"^what an?\b", text, re.I):
            text += "!"
        elif re.match(r"^(?:have|do)\s+an?\b", text, re.I):
            text += "."
        elif re.match(rf"^{aux}\s+{subject}\b", text, re.I) or re.match(rf"^(?:what|how|which)(?:\s+\w+){{0,2}}\s+{aux}\b", text, re.I) or re.match(r"^(?:why|when|where|who)\b", text, re.I):
            text += "?"
        else:
            text += "."
    return text


@dataclass(frozen=True)
class Change:
    before: str
    after: str
    note: str


@dataclass(frozen=True)
class Correction:
    original: str
    corrected: str
    changes: list[Change]
    suggestions: list[Change]


def utf16_index(text: str, offset: int) -> int:
    # LanguageTool reports Java UTF-16 offsets; Python indexes codepoints.
    units = 0
    for i, char in enumerate(text):
        if units == offset:
            return i
        units += 2 if ord(char) > 0xFFFF else 1
        if units > offset:
            raise ValueError("invalid UTF-16 offset")
    if units == offset:
        return len(text)
    raise ValueError("offset outside text")


def choose_replacement(before: str, options: list[dict]) -> str | None:
    """Keep tense for basic verb agreement; language checker alternatives can span tenses."""
    values = [x["value"] for x in options if isinstance(x.get("value"), str)]
    if not values:
        return None
    word = before.lower()
    groups = ({"am", "is", "are"}, {"was", "were"}, {"has", "have"}, {"had"}, {"do", "does"}, {"did"})
    for forms in groups:
        if word in forms:
            candidate = next((v for v in values if v.lower() in forms), None)
            if candidate is not None:
                return candidate
            # Do not silently replace a known tense with a different tense.
            if any(v.lower() in set.union(*groups) for v in values):
                return None
    return values[0]



class LocalLanguageTool:
    """Private, ephemeral loopback LanguageTool service, no external API."""
    def __init__(self):
        self._process = None
        self._port = None
        self._cancel = threading.Event()


    def close(self):
        self._cancel.set()
        p = self._process
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=3)
            except OSError:
                pass
        self._process = None
        self._port = None

    def _request(self, endpoint: str, values: dict | None = None, timeout: float = 10):
        if self._cancel.is_set():
            raise RuntimeError("Проверка остановлена.")
        data = urllib.parse.urlencode(values).encode("utf-8") if values is not None else None
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=timeout)
        try:
            if data is None:
                conn.request("GET", f"/v2/{endpoint}")
            else:
                conn.request("POST", f"/v2/{endpoint}", body=data,
                             headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"})
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f"LanguageTool local HTTP status {response.status}.")
            return json.load(response)
        finally:
            conn.close()

    def start(self):
        if self._process and self._process.poll() is None:
            return
        if self._cancel.is_set():
            raise RuntimeError("Проверка остановлена.")
        lt = resource("LanguageTool-*/languagetool-server.jar").parent
        java = resource("jdk*/bin/java.exe")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            self._port = sock.getsockname()[1]
        cmd = [str(java), "-Xms64m", "-Xmx768m", "-cp", str(lt / "languagetool-server.jar"),
               "org.languagetool.server.HTTPServer", "--port", str(self._port)]
        self._process = subprocess.Popen(cmd, cwd=str(lt), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        if self._cancel.is_set():
            self.close()
            raise RuntimeError("Проверка остановлена.")
        process = self._process
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and not self._cancel.is_set():
            if process is None or process.poll() is not None:
                raise RuntimeError(f"LanguageTool завершился с кодом {getattr(process, 'returncode', None)}.")
            try:
                languages = self._request("languages", timeout=0.75)
                if any(x.get("longCode") == "en-US" for x in languages):
                    return
            except (OSError, ValueError, RuntimeError, http.client.HTTPException):
                self._cancel.wait(0.25)
        raise RuntimeError("Не удалось запустить локальную проверку английского (LanguageTool).")

    def matches(self, text: str):
        self.start()
        return self._request("check", {"text": text, "language": "en-US", "level": "default"}, timeout=25).get("matches", [])

    def correct(self, text: str, voice: bool = False) -> Correction:
        text = text.strip()
        if not text:
            raise ValueError("Введите или произнесите английскую фразу.")
        if len(text) > 3000:
            raise ValueError("Максимум 3000 символов за одну проверку.")
        original = text
        text = normalize_speech(text) if voice else text
        changes: list[Change] = []
        if text != original:
            changes.append(Change(original, text, "Регистр и пунктуация распознанной речи"))
        # A frequent learner error: degree adverb before these verbs is idiomatic as "really".
        learner = re.match(r"^(?:I|you|we|they|he|she|it)\s+(very)(?=\s+(?:like|likes|love|loves|enjoy|enjoys|want|wants)\b)", text, re.I)
        if learner:
            a, b = learner.span(1)
            changes.append(Change(text[a:b], "really", "With these verbs, 'really' is the natural intensifier."))
            text = text[:a] + "really" + text[b:]
        allowed = {"grammar", "misspelling", "typographical", "duplication"}
        previous = {text}
        for _ in range(3):
            candidates = []
            for m in self.matches(text):
                rule = m.get("rule", {})
                options = m.get("replacements", [])
                if rule.get("issueType") not in allowed or not options:
                    continue
                try:
                    a = utf16_index(text, int(m["offset"]))
                    b = utf16_index(text, int(m["offset"]) + int(m["length"]))
                except (ValueError, KeyError, TypeError):
                    continue
                if rule.get("issueType") == "misspelling" and (voice or any(ch.isupper() for ch in text[a:b]) or len(options) > 1):
                    # A capitalized word can be a name/place; keep its alternatives visible, not forced.
                    continue
                repl = choose_replacement(text[a:b], options)
                if repl is not None and repl != text[a:b]:
                    candidates.append((a, b, repl, m.get("message", "")))
            accepted = []
            last_end = -1
            for a, b, repl, note in sorted(candidates, key=lambda row: (row[0], -(row[1] - row[0]))):
                if a < last_end:
                    continue
                accepted.append((a, b, repl, note))
                last_end = max(b, a + 1)
            corrected = text
            for a, b, repl, _ in reversed(accepted):
                corrected = corrected[:a] + repl + corrected[b:]
            if corrected == text or corrected in previous:
                break
            changes.extend(Change(text[a:b], repl, note) for a, b, repl, note in accepted)
            text = corrected
            previous.add(text)
        suggestions = []
        for m in self.matches(text):
            options = m.get("replacements", [])
            if not options:
                continue
            try:
                a = utf16_index(text, int(m["offset"]))
                b = utf16_index(text, int(m["offset"]) + int(m["length"]))
            except (KeyError, ValueError, TypeError):
                continue
            suggestions.append(Change(text[a:b], options[0]["value"], m.get("message", "")))
        return Correction(original, text, changes, suggestions)


class SpeechDecoder:
    """Vosk receives PCM16 mono; the same decoder is used for live input and fixtures."""
    def __init__(self, sample_rate: int):
        import vosk
        vosk.SetLogLevel(-1)
        self.model = vosk.Model(model_path=short_path(resource("vosk-model-small-en-us-*/README").parent))
        self.rec = vosk.KaldiRecognizer(self.model, sample_rate)
        self.parts: list[str] = []

    def feed(self, data: bytes) -> tuple[str, bool]:
        final = self.rec.AcceptWaveform(data)
        if final:
            phrase = json.loads(self.rec.Result()).get("text", "").strip()
            if phrase:
                self.parts.append(phrase)
            return " ".join(self.parts), bool(phrase)
        partial = json.loads(self.rec.PartialResult()).get("partial", "")
        return " ".join(self.parts + ([partial] if partial else [])), False

    def finish(self) -> str:
        phrase = json.loads(self.rec.FinalResult()).get("text", "").strip()
        if phrase:
            self.parts.append(phrase)
        return " ".join(self.parts)


def recognize_wav(path: Path) -> str:
    with wave.open(str(path), "rb") as f:
        if f.getnchannels() != 1 or f.getsampwidth() != 2:
            raise ValueError("Требуется WAV PCM16 mono.")
        decoder = SpeechDecoder(f.getframerate())
        while data := f.readframes(max(1, f.getframerate() // 10)):
            decoder.feed(data)
        return decoder.finish()






