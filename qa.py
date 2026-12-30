from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path

from engine import ROOT, LocalLanguageTool, recognize_wav, normalize_speech, utf16_index, choose_replacement


def selftest():
    groups = []
    engine = LocalLanguageTool()
    started = time.monotonic()
    try:
        before = time.monotonic()
        engine.start()
        elapsed = round(time.monotonic() - before, 2)
        # Read only the exact listener lines belonging to this newly started Java PID.
        report = subprocess.run(["netstat.exe", "-ano", "-p", "TCP"], capture_output=True, text=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=15)
        rows = [row.split() for row in report.stdout.splitlines() if row.strip().endswith(" " + str(engine._process.pid))]
        own_port = [row for row in rows if len(row) >= 5 and row[1].endswith(":" + str(engine._port)) and row[2].endswith(":0")]
        assert own_port and all(row[1] == f"127.0.0.1:{engine._port}" or row[1] == f"[::1]:{engine._port}" for row in own_port), own_port
        groups.append({"test": "local grammar service bound to loopback only", "pass": True, "startup_seconds": elapsed})

        pairs = [
            ("She go to school every day.", "She goes to school every day."),
            ("I has a apple.", "I have an apple."),
            ("He don't like coffee.", "He doesn't like coffee."),
            ("I am agree with you.", "I agree with you."),
            ("We was at home yesterday.", "We were at home yesterday."),
            ("I want to improve my English.", "I want to improve my English."),
            ("Alyona has 17 apples.", "Alyona has 17 apples."),
            ("I very like chess.", "I really like chess."),
            ("She very much likes chess.", "She very much likes chess."),
            ("🙂 I has a apple.", "🙂 I have an apple."),
        ]
        outcomes = []
        for original, expected in pairs:
            actual = engine.correct(original).corrected
            assert actual == expected, (original, expected, actual)
            outcomes.append({"original": original, "corrected": actual})
        groups.append({"test": "actual grammar and unchanged valid sentence", "pass": True, "cases": outcomes})

        speech = [
            ("she_go.wav", "she go to school every day", "She goes to school every day."),
            ("i_has.wav", "i has an apple", "I have an apple."),
            ("he_dont.wav", "he doesn't like coffee", "He doesn't like coffee."),
            ("we_was.wav", "we was at home yesterday", "We were at home yesterday."),
        ]
        outcomes = []
        for f, expected_recognition, expected_correction in speech:
            recognized = recognize_wav(ROOT / "tests" / f)
            corrected = engine.correct(recognized, voice=True).corrected
            assert recognized == expected_recognition and corrected == expected_correction, (f, recognized, corrected)
            outcomes.append({"wav": f, "recognized": recognized, "corrected": corrected})
        groups.append({"test": "real Vosk -> LanguageTool on 4 synthetic local English SAPI WAV files", "pass": True, "cases": outcomes})

        assert utf16_index("🙂 I", 3) == 2
        assert normalize_speech("does she like music") == "Does she like music?"
        assert normalize_speech("what a beautiful day") == "What a beautiful day!"
        assert engine.correct("What a beautiful day", voice=True).corrected == "What a beautiful day!"
        assert normalize_speech("have a nice day") == "Have a nice day."
        assert choose_replacement("was", [{"value": "are"}, {"value": "were"}]) == "were"
        for text in ("", "x" * 3001):
            try:
                engine.correct(text)
                raise AssertionError("input validation accepted invalid text")
            except ValueError:
                pass
        groups.append({"test": "text normalization, UTF16 and input limits", "pass": True})

        import sounddevice as sd
        devices = sd.query_devices()
        inputs = [i for i, d in enumerate(devices) if d["max_input_channels"] > 0]
        verified = 0
        for i in inputs:
            try:
                sd.check_input_settings(device=i, channels=1, dtype="int16", samplerate=int(devices[i]["default_samplerate"]))
                verified += 1
            except sd.PortAudioError:
                pass
        groups.append({"test": "PortAudio microphone enumeration / format checks (no capture)", "pass": True,
                       "input_devices": len(inputs), "format_supported": verified})
    except Exception as exc:
        groups.append({"test": "failure", "pass": False, "error": repr(exc)})
    finally:
        process = engine._process
        engine.close()
    closed = not process or process.poll() is not None
    groups.append({"test": "LanguageTool child process stopped", "pass": closed})
    return {"pass": all(g["pass"] for g in groups), "groups": groups, "seconds": round(time.monotonic()-started, 2),
            "packaged": bool(getattr(sys, "frozen", False))}


def smoke(screenshot: Path | None):
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from app import SpeakFix, STYLE
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    win = SpeakFix()
    win.show()
    QTest.qWait(250)
    assert win.listener is None and not win.busy() and win.engine._process is None
    assert not win.fix.isEnabled() and not win.copy.isEnabled()
    win.original.setPlainText("I has a apple.")
    assert win.fix.isEnabled()
    QTest.mouseClick(win.fix, Qt.MouseButton.LeftButton)
    deadline = time.monotonic() + 75
    while win.busy() and time.monotonic() < deadline:
        QTest.qWait(100)
    QTest.qWait(250)
    assert not win.busy() and not win.error, win.error
    assert win.corrected.toPlainText() == "I have an apple.", win.corrected.toPlainText()
    assert win.copy.isEnabled() and "have" in win.changes.toPlainText()
    if screenshot:
        assert win.grab().save(str(screenshot))
    # This test uses the offscreen platform and leaves the normal Windows clipboard untouched.
    if app.platformName() == "offscreen":
        QTest.mouseClick(win.copy, Qt.MouseButton.LeftButton)
        assert app.clipboard().text() == "I have an apple."
    voice_available = win.tts is not None
    win.original.setPlainText("another sentence")
    assert not win.corrected.toPlainText() and not win.copy.isEnabled()
    QTest.mouseClick(win.clear, Qt.MouseButton.LeftButton)
    assert not win.original.toPlainText() and not win.fix.isEnabled()
    process = win.engine._process
    win.close()
    QTest.qWait(200)
    assert not process or process.poll() is not None
    return {"pass": True, "packaged": bool(getattr(sys, "frozen", False)),
            "ui": ["microphone idle at launch", "typed input", "correct clicked", "actual corrected text",
                   "visible explanation", "copy (offscreen only)", "stale result cleared on edit",
                   "reset", "child process shutdown"], "english_voice_available": voice_available,
            "platform": app.platformName()}


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--self-test", action="store_true")
    group.add_argument("--smoke", action="store_true")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--screenshot", type=Path)
    args = parser.parse_args()
    try:
        result = selftest() if args.self_test else smoke(args.screenshot)
    except Exception as exc:
        result = {"pass": False, "error": repr(exc), "traceback": traceback.format_exc()}
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())



