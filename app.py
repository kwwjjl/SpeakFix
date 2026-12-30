from __future__ import annotations

import array
import math
import queue
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QLocale
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QMainWindow,
    QProgressBar, QPushButton, QPlainTextEdit, QVBoxLayout, QWidget,
)
from engine import LocalLanguageTool, SpeechDecoder, ROOT

VERSION = "1.0"

STYLE = """
QMainWindow, QWidget { background:#101523; color:#e9edf6; font-family:'Segoe UI'; font-size:13px; }
QFrame#card { background:#191f30; border:1px solid #2b354d; border-radius:17px; }
QFrame#header { background:#101523; }
QLabel { background:transparent; border:0; }
QLabel#title { font-size:31px; font-weight:750; color:#f6f7fb; }
QLabel#section { font-size:17px; font-weight:650; }
QLabel#eyebrow { color:#67e8b2; font-size:11px; font-weight:700; letter-spacing:2px; }
QLabel#muted { color:#9ba9bf; font-size:12px; }
QLabel#status { color:#a8b8ce; font-size:13px; }
QLabel#badge { color:#67e8b2; border:1px solid #38635b; border-radius:10px; padding:6px 10px; background:#17322f; }
QPushButton { background:#273449; color:#f1f5fa; font-weight:600; border:1px solid #3a4a64;
 border-radius:11px; padding:10px 15px; min-height:21px; }
QPushButton:hover { background:#354760; }
QPushButton:pressed { background:#223347; }
QPushButton:disabled { background:#202737; color:#748198; border-color:#2e394c; }
QPushButton#primary { background:#75e3b1; color:#102b25; border-color:#83e9c1; font-weight:750; }
QPushButton#primary:hover { background:#a1f3ce; }
QPushButton#primary:disabled { background:#25382f; color:#8dafa0; border-color:#35483f; }
QPushButton#record { background:#f17f91; color:#26121a; border-color:#f193a5; }
QPlainTextEdit { background:#111827; border:1px solid #33415a; border-radius:11px;
 padding:11px; color:#edf5ff; selection-background-color:#377765; font-size:18px; }
QPlainTextEdit:focus { border-color:#6cdab1; }
QPlainTextEdit#changes { font-size:12px; color:#bfc9db; }
QComboBox { background:#141e30; color:#d7e0ef; border:1px solid #37445f; border-radius:8px;
 padding:8px 11px; min-width:190px; }
QComboBox QAbstractItemView { background:#202a3c; color:#e6edf8; selection-background-color:#315b57; }
QProgressBar { background:#253248; border:none; border-radius:4px; height:9px; max-height:9px; }
QProgressBar::chunk { background:#75e3b1; border-radius:4px; }
"""


def label(text: str, obj: str = "") -> QLabel:
    w = QLabel(text)
    if obj:
        w.setObjectName(obj)
    w.setWordWrap(True)
    return w


def card():
    w = QFrame()
    w.setObjectName("card")
    layout = QVBoxLayout(w)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(11)
    return w, layout


def button(text: str, obj: str = ""):
    b = QPushButton(text)
    if obj:
        b.setObjectName(obj)
    return b


class ListenThread(QThread):
    partial = Signal(str)
    opened = Signal(str)
    volume = Signal(int)
    phrase = Signal(str)
    failure = Signal(str)

    def __init__(self, device):
        super().__init__()
        self.device = device
        self.stop_event = threading.Event()
        self.audio = queue.Queue(maxsize=40)
        self.overload = threading.Event()

    def stop(self):
        self.stop_event.set()

    def run(self):
        try:
            import sounddevice as sd
            info = sd.query_devices(self.device if self.device is not None else sd.default.device[0], "input")
            rates = [16000, int(info["default_samplerate"])]
            selected_rate = None
            for rate in dict.fromkeys(rates):
                try:
                    sd.check_input_settings(device=self.device, channels=1, dtype="int16", samplerate=rate)
                    selected_rate = rate
                    break
                except sd.PortAudioError:
                    continue
            if selected_rate is None:
                raise RuntimeError("Микрофон не поддерживает доступный формат записи.")
            decoder = SpeechDecoder(selected_rate)
            if self.stop_event.is_set():
                return

            def callback(data, frames, time_info, status):
                if self.stop_event.is_set():
                    return
                if status.input_overflow:
                    self.overload.set()
                    return
                try:
                    self.audio.put_nowait(bytes(data))
                except queue.Full:
                    self.overload.set()

            with sd.RawInputStream(device=self.device, channels=1, dtype="int16",
                                   samplerate=selected_rate, blocksize=selected_rate // 10, callback=callback):
                self.opened.emit(f"Микрофон включён · {info['name']}")
                deadline = time.monotonic() + 30
                while not self.stop_event.is_set() and time.monotonic() < deadline:
                    if self.overload.is_set():
                        raise RuntimeError("Запись перегружена. Повторите фразу.")
                    try:
                        data = self.audio.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    samples = array.array("h")
                    samples.frombytes(data)
                    if samples:
                        rms = math.sqrt(sum(x * x for x in samples) / len(samples))
                        self.volume.emit(int(max(0, min(100, 100 * (20 * math.log10(max(rms, 1) / 32768) + 60) / 60))))
                    text, finished = decoder.feed(data)
                    self.partial.emit(text)
                    if finished:
                        break
                self.stop_event.set()
            while not self.audio.empty():
                decoder.feed(self.audio.get_nowait())
            text = decoder.finish()
            self.phrase.emit(text)
        except Exception as exc:
            self.failure.emit(str(exc))
        finally:
            self.volume.emit(0)


class CorrectThread(QThread):
    result = Signal(object)
    failure = Signal(str)

    def __init__(self, engine, text, voice):
        super().__init__()
        self.engine = engine
        self.text = text
        self.voice = voice

    def run(self):
        try:
            self.result.emit(self.engine.correct(self.text, self.voice))
        except Exception as exc:
            self.failure.emit(str(exc))


class SpeakFix(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SpeakFix · English coach")
        if (ROOT / "speakfix.ico").exists():
            self.setWindowIcon(QIcon(str(ROOT / "speakfix.ico")))
        self.resize(1020, 755)
        self.setMinimumSize(800, 640)
        self.listener = None
        self.corrector = None
        self.engine = LocalLanguageTool()
        self.closing = False
        self.tts = None
        self.result = None
        self.error = ""
        self.setup_window()
        self.load_devices()
        self.load_voice()
        self.update_buttons()

    def setup_window(self):
        root = QWidget()
        self.setCentralWidget(root)
        main = QVBoxLayout(root)
        main.setContentsMargins(24, 20, 24, 16)
        main.setSpacing(14)

        titlebar = QHBoxLayout()
        headings = QVBoxLayout()
        headings.setSpacing(3)
        headings.addWidget(label("YOUR OFFLINE ENGLISH COACH", "eyebrow"))
        headings.addWidget(label("SpeakFix", "title"))
        headings.addWidget(label("Произнеси фразу — получи исправленный английский.", "muted"))
        titlebar.addLayout(headings, 1)
        titlebar.addWidget(label("●  ЛОКАЛЬНО", "badge"), 0, Qt.AlignmentFlag.AlignTop)
        main.addLayout(titlebar)

        mic, m = card()
        row = QHBoxLayout()
        row.addWidget(label("01 / Микрофон", "section"), 1)
        self.listen = button("●  Слушать", "primary")
        self.listen.clicked.connect(self.toggle_listen)
        row.addWidget(self.listen)
        m.addLayout(row)
        devices = QHBoxLayout()
        devices.addWidget(label("Устройство:", "muted"))
        self.devices = QComboBox()
        self.devices.setToolTip("Выберите микрофон перед записью")
        devices.addWidget(self.devices, 1)
        self.refresh = button("Обновить")
        self.refresh.clicked.connect(self.load_devices)
        devices.addWidget(self.refresh)
        m.addLayout(devices)
        self.level = QProgressBar()
        self.level.setRange(0, 100)
        self.level.setTextVisible(False)
        self.level.setAccessibleName("Уровень входного сигнала")
        m.addWidget(self.level)
        self.status = label("Готово. Микрофон выключен.", "status")
        m.addWidget(self.status)
        m.addWidget(label("Запись начинается только по нажатию кнопки. После паузы фраза исправляется автоматически.", "muted"))
        main.addWidget(mic)

        textrow = QHBoxLayout()
        textrow.setSpacing(14)
        left, l = card()
        l.addWidget(label("02 / Что услышано", "section"))
        l.addWidget(label("Можно поправить распознавание вручную или набрать свою фразу.", "muted"))
        self.original = QPlainTextEdit()
        self.original.setPlaceholderText("Например: She go to school every day.")
        self.original.textChanged.connect(self.on_input_change)
        l.addWidget(self.original, 1)
        actions = QHBoxLayout()
        self.fix = button("Исправить", "primary")
        self.fix.clicked.connect(lambda: self.start_correction(False))
        actions.addWidget(self.fix)
        self.clear = button("Очистить")
        self.clear.clicked.connect(self.clear_all)
        actions.addWidget(self.clear)
        l.addLayout(actions)
        textrow.addWidget(left, 1)

        right, r = card()
        r.addWidget(label("03 / Правильный английский", "section"))
        r.addWidget(label("Исправление грамматики и письма; смысл можно сверить с исходной фразой.", "muted"))
        self.corrected = QPlainTextEdit()
        self.corrected.setReadOnly(True)
        self.corrected.setPlaceholderText("Исправленная фраза появится здесь…")
        r.addWidget(self.corrected, 1)
        actions2 = QHBoxLayout()
        self.copy = button("Копировать", "primary")
        self.copy.clicked.connect(self.copy_result)
        self.say = button("▶ Озвучить")
        self.say.clicked.connect(self.speak)
        actions2.addWidget(self.copy)
        actions2.addWidget(self.say)
        r.addLayout(actions2)
        textrow.addWidget(right, 1)
        main.addLayout(textrow, 1)

        details, d = card()
        d.addWidget(label("04 / Что изменилось", "section"))
        self.changes = QPlainTextEdit()
        self.changes.setObjectName("changes")
        self.changes.setReadOnly(True)
        self.changes.setMaximumHeight(112)
        self.changes.setPlaceholderText("Здесь будут исправленные слова и замечания LanguageTool.")
        d.addWidget(self.changes)
        main.addWidget(details)
        footer = QHBoxLayout()
        footer.addWidget(label("Vosk · LanguageTool · локальная озвучка Windows. Записи и тексты не сохраняются.", "muted"), 1)
        footer.addWidget(label(f"SpeakFix v{VERSION}", "muted"))
        main.addLayout(footer)

    def load_devices(self):
        if self.listener and self.listener.isRunning():
            return
        self.devices.clear()
        try:
            import sounddevice as sd
            available = sd.query_devices()
            default = sd.default.device[0]
            for i, dev in enumerate(available):
                if dev["max_input_channels"] > 0:
                    self.devices.addItem(dev["name"], i)
                    if i == default:
                        self.devices.setCurrentIndex(self.devices.count() - 1)
            if not self.devices.count():
                self.status.setText("Микрофон не найден. Текстовый режим доступен.")
        except Exception as exc:
            self.status.setText(f"Микрофон недоступен. Можно ввести текст. ({exc})")
        self.update_buttons()

    def load_voice(self):
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech
            if "sapi" not in QTextToSpeech.availableEngines():
                return
            self.tts = QTextToSpeech("sapi", self)
            locale = next((x for x in self.tts.availableLocales() if x.name() == "en_US"), None)
            locale = locale or next((x for x in self.tts.availableLocales() if x.language() == QLocale.Language.English), None)
            if locale is None:
                self.tts = None
                return
            self.tts.setLocale(locale)
            voices = self.tts.availableVoices()
            if not voices:
                self.tts = None
            else:
                self.tts.setVoice(voices[0])
                self.tts.setRate(-0.12)
        except Exception:
            self.tts = None

    def busy(self):
        return bool((self.listener and self.listener.isRunning()) or (self.corrector and self.corrector.isRunning()))

    def update_buttons(self):
        listening = bool(self.listener and self.listener.isRunning())
        correcting = bool(self.corrector and self.corrector.isRunning())
        self.listen.setEnabled(not correcting and (listening or self.devices.count() > 0))
        self.devices.setEnabled(not listening)
        self.refresh.setEnabled(not listening)
        self.fix.setEnabled(not listening and not correcting and bool(self.original.toPlainText().strip()))
        self.original.setReadOnly(listening or correcting)
        self.clear.setEnabled(not self.busy())
        has_result = bool(self.corrected.toPlainText().strip()) and not self.busy()
        self.copy.setEnabled(has_result)
        self.say.setEnabled(has_result and self.tts is not None)

    def on_input_change(self):
        if not self.busy() and self.result and self.original.toPlainText().strip() != self.result.original:
            self.corrected.clear()
            self.changes.clear()
            self.result = None
        self.update_buttons()

    def toggle_listen(self):
        if self.listener and self.listener.isRunning():
            self.listener.stop()
            self.status.setText("Остановка микрофона…")
            return
        if self.busy() or not self.devices.count():
            return
        if self.tts:
            self.tts.stop()
        self.clear_all()
        self.error = ""
        self.listener = ListenThread(self.devices.currentData())
        self.listener.partial.connect(self.original.setPlainText)
        self.listener.opened.connect(self.status.setText)
        self.listener.volume.connect(self.level.setValue)
        self.listener.failure.connect(self.on_listen_failure)
        self.listener.phrase.connect(self.on_phrase)
        self.listener.finished.connect(self.on_listen_finished)
        self.status.setText("Загрузка Vosk… микрофон включится после загрузки.")
        self.listen.setText("■ Стоп и исправить")
        self.listen.setObjectName("record")
        self.listen.style().unpolish(self.listen)
        self.listen.style().polish(self.listen)
        self.listener.start()
        self.update_buttons()

    def on_listen_failure(self, message):
        self.error = message
        self.status.setText("Микрофон выключен · " + message)

    def on_phrase(self, text):
        self.original.setPlainText(text)

    def on_listen_finished(self):
        self.level.setValue(0)
        self.listen.setText("●  Слушать")
        self.listen.setObjectName("primary")
        self.listen.style().unpolish(self.listen)
        self.listen.style().polish(self.listen)
        if self.closing:
            QTimer.singleShot(0, self.close)
            return
        if not self.error:
            if self.original.toPlainText().strip():
                self.start_correction(True)
            else:
                self.status.setText("Микрофон выключен. Речь не распознана, попробуйте ещё раз.")
        self.update_buttons()

    def start_correction(self, voice=False):
        if self.busy() or self.closing:
            return
        text = self.original.toPlainText()
        if not text.strip():
            return
        self.error = ""
        self.result = None
        self.corrected.clear()
        self.changes.clear()
        self.status.setText("Микрофон выключен. Исправляю фразу локально…")
        self.corrector = CorrectThread(self.engine, text, voice)
        self.corrector.result.connect(self.on_result)
        self.corrector.failure.connect(self.on_correct_failure)
        self.corrector.finished.connect(self.on_correct_finished)
        self.corrector.start()
        self.update_buttons()

    def on_result(self, result):
        self.result = result
        self.corrected.setPlainText(result.corrected)
        lines = [f"{x.before or '∅'} → {x.after or '∅'}  ·  {x.note}" for x in result.changes]
        if result.suggestions:
            lines.append("Дополнительные замечания (не применены автоматически):")
            lines.extend(f"{x.before or '∅'} → {x.after or '∅'}  ·  {x.note}" for x in result.suggestions)
        if not lines:
            lines = ["LanguageTool не предложил исправлений. Это не гарантирует идеальный английский."]
        self.changes.setPlainText("\n".join(lines))
        self.status.setText("Готово. Микрофон выключен. Сверьте смысл исправленной фразы.")

    def on_correct_failure(self, message):
        self.error = message
        self.status.setText(f"Ошибка локальной проверки: {message}")
        self.engine.close()
        self.engine = LocalLanguageTool()

    def on_correct_finished(self):
        if self.closing:
            self.engine.close()
            QTimer.singleShot(0, self.close)
        else:
            self.update_buttons()

    def copy_result(self):
        if self.corrected.toPlainText():
            QApplication.clipboard().setText(self.corrected.toPlainText())
            self.status.setText("Исправленная фраза скопирована.")

    def speak(self):
        if self.tts and self.corrected.toPlainText() and not self.busy():
            self.tts.stop()
            self.tts.say(self.corrected.toPlainText())

    def clear_all(self):
        if self.busy():
            return
        self.result = None
        self.error = ""
        self.original.clear()
        self.corrected.clear()
        self.changes.clear()
        if self.tts:
            self.tts.stop()
        self.status.setText("Готово. Микрофон выключен.")
        self.update_buttons()

    def closeEvent(self, event):
        self.closing = True
        if self.tts:
            self.tts.stop()
        if self.listener and self.listener.isRunning():
            self.listener.stop()
        if self.corrector and self.corrector.isRunning():
            self.engine.close()
        if self.busy():
            self.status.setText("Завершаю запись и проверку…")
            event.ignore()
        else:
            self.engine.close()
            event.accept()


def run():
    app = QApplication(sys.argv)
    app.setApplicationName("SpeakFix")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    win = SpeakFix()
    win.show()
    return app.exec()

