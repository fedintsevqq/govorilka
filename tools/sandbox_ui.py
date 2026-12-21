"""Песочница: настоящая Говорилка в браузере.

Окно приложения рисуется в offscreen и отдаётся картинкой, а клики, колесо и клавиши
из браузера приходят сюда и превращаются в обычные события Qt. Данные (календарь,
настройки) лежат в .sandbox_data — в рабочей папке, рядом с кодом.

Запуск: env PYTHONPATH=. QT_QPA_PLATFORM=offscreen .venv/bin/python tools/sandbox_ui.py
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / ".sandbox_data"
PORT = int(os.environ.get("SANDBOX_PORT", "8765"))

# данные песочницы — в рабочей папке, чтобы пережить перезапуск (импорт config — до всего Qt)
import govorilka.config as config  # noqa: E402

config.DATA_DIR = DATA
DATA.mkdir(exist_ok=True)

_commands: queue.Queue[dict] = queue.Queue()
_state: dict = {"frame": b"", "root": None}
_PROBE_THRESHOLD = 900  # сумма отклонений серой копии160×106: пульсация кольца (~600 пикселей) не проходит
_frame_ready = threading.Condition()  # будит long-poll /poll и ответ на клик, когда кадр свежий

INDEX = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Говорилка — песочница</title>
<style>
  body { margin:0; background:#0b0e13; color:#c9d1e0; font:14px/1.45 system-ui,sans-serif; }
  header { padding:10px 16px; display:flex; gap:14px; align-items:baseline; flex-wrap:wrap; }
  header b { color:#fff; font-size:15px; }
  .hint { color:#8a90a0; font-size:13px; }
  .stage { padding:0 12px 16px; }
  img { max-width:100%; height:auto; display:block; border:1px solid #232a35; border-radius:10px;
        background:#101418; cursor:default; }
  .bar { position:sticky; bottom:0; display:flex; gap:8px; padding:10px 16px; background:#12161d;
         border-top:1px solid #232a35; }
  input { flex:1; background:#1a202a; border:1px solid #2b3444; color:#e6ebf5; border-radius:8px;
          padding:9px 12px; font-size:14px; }
  button { background:#2563eb; border:0; color:#fff; border-radius:8px; padding:9px 16px; font-size:14px; cursor:pointer; }
  button.ghost { background:#232a35; }
</style></head>
<body>
<header>
  <b>Говорилка — живой экран</b>
  <span class="hint">Кликайте и печатайте прямо в окне ниже. Первый запуск: нажмите «Пропустить» в приветствии, затем чип «Календарь» сверху.</span>
</header>
<div class="stage"><img id="screen" alt="Экран Говорилки" draggable="false"></div>
<div class="bar">
  <input id="text" placeholder="Текст для поля приложения (Enter — ввод, Esc — отмена)" autocomplete="off">
  <button id="send">Ввод</button>
  <button class="ghost" id="esc">Esc</button>
  <button class="ghost" id="tab">Tab</button>
  <button class="ghost" id="left">←</button>
  <button class="ghost" id="right">→</button>
</div>
<script>
const img = document.getElementById('screen');
// long-poll: один запрос висит, пока экран не изменится, — кадр приходит сразу, без опроса
let since = 0;
function show(blob, id) {
  const url = URL.createObjectURL(blob);
  const prev = img.src.startsWith('blob:') ? img.src : null;
  img.onload = () => { if (prev) URL.revokeObjectURL(prev); };
  img.src = url;
  if (id) since = id;
}
async function pump() {
  for (;;) {
    try {
      const r = await fetch('/poll?since=' + since, {cache: 'no-store'});
      if (r.status === 200) {
        const id = Number(r.headers.get('X-Frame-Id') || 0);
        const blob = await r.blob();
        if (id > since || !img.src) show(blob, id);
        else since = id;
      }
    } catch (e) { await new Promise(res => setTimeout(res, 400)); }
  }
}
pump();

function post(path, body) {
  fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
    .then(async r => {
      // сервер в ответ прислал свежий кадр — показываем сразу, не дожидаясь опроса
      if ((r.headers.get('Content-Type') || '').startsWith('image/jpeg')) {
        const id = Number(r.headers.get('X-Frame-Id') || 0);
        show(await r.blob(), id || since + 1);
      }
    })
    .catch(() => {});
}
function toFrame(ev) {
  const r = img.getBoundingClientRect();
  const w = img.naturalWidth, h = img.naturalHeight;
  if (!w || !h || !r.width) return null;   // кадр ещё не пришёл
  return { x: (ev.clientX - r.left) * (w / r.width),
           y: (ev.clientY - r.top) * (h / r.height) };
}
img.addEventListener('click', ev => { const p = toFrame(ev); if (p) post('/click', p); });
img.addEventListener('contextmenu', ev => ev.preventDefault());
img.addEventListener('wheel', ev => { ev.preventDefault(); const p = toFrame(ev);
  if (p) post('/wheel', Object.assign(p, { delta: ev.deltaY > 0 ? -120 : 120 })); }, {passive:false});

const KEYMAP = { Enter:'Return', Backspace:'Backspace', Escape:'Escape', Tab:'Tab', Delete:'Delete',
  ArrowLeft:'Left', ArrowRight:'Right', ArrowUp:'Up', ArrowDown:'Down', Home:'Home', End:'End',
  PageUp:'PageUp', PageDown:'PageDown' };
document.addEventListener('keydown', ev => {
  if (ev.target.tagName === 'INPUT') return;          // поле внизу — ввод в него
  if (ev.ctrlKey || ev.metaKey || ev.altKey) { /* модификаторы уходят приложению */ }
  const special = KEYMAP[ev.key];
  const text = (!special && ev.key.length === 1) ? ev.key : '';
  if (!special && !text) return;
  ev.preventDefault();
  post('/key', { key: special || 'text', text: text, ctrl: ev.ctrlKey, shift: ev.shiftKey,
                 alt: ev.altKey, meta: ev.metaKey });
});

function sendLine() {
  const el = document.getElementById('text');
  if (el.value) { post('/key', { key:'text', text: el.value, ctrl:false, shift:false, alt:false, meta:false }); el.value=''; }
  post('/key', { key:'Return', text:'', ctrl:false, shift:false, alt:false, meta:false });
}
document.getElementById('send').onclick = sendLine;
document.getElementById('text').addEventListener('keydown', ev => {
  if (ev.key === 'Enter') { ev.preventDefault(); sendLine(); }
  if (ev.key === 'Escape') { ev.preventDefault(); ev.target.value = '';
    post('/key', { key:'Escape', text:'', ctrl:false, shift:false, alt:false, meta:false }); }
});
const simple = { esc:'Escape', tab:'Tab', left:'Left', right:'Right' };
for (const id in simple) document.getElementById(id).onclick = () =>
  post('/key', { key: simple[id], text:'', ctrl:false, shift:false, alt:false, meta:false });
</script></body></html>
"""


def seed_calendar() -> None:
    """Несколько встреч на ближайшие дни, чтобы календарь сразу выглядел живым."""
    path = DATA / "calendar.json"
    if path.exists():
        return
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    def event(days: int, hour: int, minute: int, title: str, place: str) -> dict:
        start = today + timedelta(days=days)
        start = start.replace(hour=hour, minute=minute)
        end = start.replace(hour=hour + 1)
        return {"uid": f"demo{days}{hour}", "title": title, "start": start.isoformat(),
                "end": end.isoformat(), "notes": "", "location": place, "source": "local",
                "calendar": "local", "href": ""}

    events = [
        event(2, 15, 0, "Планёрка с отделом", "Переговорная"),
        event(4, 11, 30, "Созвон с клиентом", "https://example.com/room"),
        event(6, 10, 0, "Демонстрация новой версии", ""),
    ]
    path.write_text(json.dumps(events, ensure_ascii=False, indent=1), encoding="utf-8")


KEYMAP = {
    "Return": 0x01000004, "Enter": 0x01000004, "Backspace": 0x01000003, "Escape": 0x01000000,
    "Tab": 0x01000001, "Delete": 0x01000005, "Left": 0x01000012, "Right": 0x01000014,
    "Up": 0x01000013, "Down": 0x01000015, "Home": 0x01000010, "End": 0x01000011,
    "PageUp": 0x01000016, "PageDown": 0x01000017,
}  # Qt.Key_* — коды совпадают во всех платформах


def apply_command(cmd: dict) -> None:
    """Одна команда из браузера — одно событие Qt (в главном потоке, через очередь)."""
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent

    root = _state["root"]
    if root is None:
        return
    kind = cmd.get("kind")
    if kind == "click":
        pos = QPointF(float(cmd["x"]), float(cmd["y"]))
        for event_type, button in ((QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
                                   (QEvent.Type.MouseButtonRelease, Qt.MouseButton.LeftButton)):
            QCoreApplication.postEvent(
                root,
                QMouseEvent(event_type, pos, pos, button, button, Qt.KeyboardModifier.NoModifier),
            )
    elif kind == "wheel":
        pos = QPointF(float(cmd["x"]), float(cmd["y"]))
        QCoreApplication.postEvent(
            root,
            QWheelEvent(pos, pos, QPoint(), QPoint(0, int(cmd.get("delta", -120))),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.NoScrollPhase, False),
        )
    elif kind == "key":
        mods = Qt.KeyboardModifier.NoModifier
        if cmd.get("ctrl"):
            mods |= Qt.KeyboardModifier.ControlModifier
        if cmd.get("shift"):
            mods |= Qt.KeyboardModifier.ShiftModifier
        if cmd.get("alt"):
            mods |= Qt.KeyboardModifier.AltModifier
        if cmd.get("meta"):
            mods |= Qt.KeyboardModifier.MetaModifier
        name = str(cmd.get("key", "text"))
        text = str(cmd.get("text", ""))
        # корень в этом приложении — само окно QQuickWindow; события шлём в окно:
        # оконная доставка сама раздаёт их элементу в фокусе и сперва проверяет
        # Shortcut'ы (прямая доставка в фокус ни ввод, ни Esc до окон не доводила)
        from PySide6.QtQuick import QQuickWindow

        window = root if isinstance(root, QQuickWindow) else root.window()
        target = window if window is not None else root

        def key_code(char: str) -> int:
            # настоящий код клавиши нужен не только спецклавишам: с Key_unknown
            # поля ввода строчные буквы просто не вставляли
            if char == " ":
                return int(Qt.Key.Key_Space)
            if len(char) == 1 and char.isascii() and char.isprintable():
                return ord(char.upper()) if char.isalpha() else ord(char)
            return int(Qt.Key.Key_unknown)

        # длинный текст из нижнего поля шлём посимвольно — как настоящую печать
        if name in KEYMAP:
            events = [(KEYMAP[name], mods, text)]
        elif text:
            events = [
                (
                    key_code(char),
                    mods | (Qt.KeyboardModifier.ShiftModifier if char.isupper() else Qt.KeyboardModifier.NoModifier),
                    char,
                )
                for char in text
            ]
        elif len(name) == 1:
            events = [(key_code(name), mods, name)]
        else:
            events = [(int(Qt.Key.Key_unknown), mods, text)]
        for key, event_mods, event_text in events:
            QCoreApplication.postEvent(target, QKeyEvent(QEvent.Type.KeyPress, key, event_mods, event_text))
            QCoreApplication.postEvent(target, QKeyEvent(QEvent.Type.KeyRelease, key, event_mods, ""))


def render_loop() -> None:
    """Живёт в главном потоке Qt: раз в 80 мс разбирает команды браузера и снимает кадр."""
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt, QTimer
    from PySide6.QtGui import QImage

    root = _state["root"]
    if root is None:
        return

    def tick() -> None:
        # команды — до кадра: отклик на клик уходит в тот же тик, а не через следующий
        while True:
            try:
                apply_command(_commands.get_nowait())
            except queue.Empty:
                break
        image = root.grabWindow()
        if image.isNull():
            return
        # мелкая серая копия: пока экран не изменился заметно (пульсация кнопки записи — не в счёт),
        # кадр в браузер не уходит и канал не засоряется
        small = image.convertToFormat(QImage.Format.Format_Grayscale8).scaled(
            160, 106, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation
        )
        probe = bytes(small.constBits())
        previous = _state.get("probe")
        _state["probe"] = probe
        if previous is not None and len(probe) == len(previous):
            delta = sum(abs(a - b) for a, b in zip(probe, previous, strict=False))
            if delta < _PROBE_THRESHOLD:
                return  # экран не изменился — кадр уже лежит в _state["frame"]
        buffer = QByteArray()
        writer = QBuffer(buffer)
        writer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(writer, "JPG", 50)
        _state["frame"] = bytes(buffer)
        _state["frame_id"] = int(_state.get("frame_id", 0)) + 1
        with _frame_ready:
            _frame_ready.notify_all()  # разбудить ожидающие /poll и ответ на клик

    timer = QTimer()  # без ссылки сборщик мусора убьёт таймер — держим в состоянии
    timer.timeout.connect(tick)
    timer.start(80)  # кадр и команды браузера — 12 раз в секунду, grab занимает ~11 мс
    _state["timer"] = timer


def serve() -> None:
    """HTTP-часть: картинка кадра и приём кликов/клавиш — в отдельном потоке."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:  # тишина в консоли
            pass

        def _send(self, code: int, content_type: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/poll"):
                # long-poll: держим запрос, пока кадр не станет новее, чем видел браузер
                try:
                    since = int(self.path.split("since=")[1])
                except (IndexError, ValueError):
                    since = 0
                with _frame_ready:
                    deadline = time.monotonic() + 5.0
                    while _state.get("frame_id", 0) <= since:
                        left = deadline - time.monotonic()
                        if left <= 0:
                            break
                        _frame_ready.wait(timeout=left)
                self._send_frame()
            elif self.path.startswith("/frame.jpg"):
                frame = _state["frame"] or b"\xff\xd8\xff\xd9"
                tag = f'"{_state.get("frame_id", 0)}"'
                if self.headers.get("If-None-Match") == tag:
                    self.send_response(304)
                    self.send_header("ETag", tag)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(frame)))
                self.send_header("ETag", tag)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(frame)
            elif self.path.startswith("/stream"):
                self._stream()  # запасной путь: поток для тех, кто идёт мимо прокси
            else:
                self._send(200, "text/html; charset=utf-8", INDEX.encode("utf-8"))

        def _send_frame(self) -> None:
            """Свежий кадр с номером версии — браузер сразу видит изменение."""
            frame = _state["frame"] or b"\xff\xd8\xff\xd9"
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(frame)))
            self.send_header("X-Frame-Id", str(_state.get("frame_id", 0)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(frame)

        def _stream(self) -> None:
            """Непрерывный поток кадров: новый байт только когда экран изменился — канал не засоряем."""
            import time

            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            last = b""
            try:
                while True:
                    frame = _state["frame"]
                    if frame and frame != last:
                        self.wfile.write(
                            b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                            + str(len(frame)).encode("ascii")
                            + b"\r\n\r\n"
                            + frame
                            + b"\r\n"
                        )
                        self.wfile.flush()
                        last = frame
                    time.sleep(0.04)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return  # браузер закрыл вкладку

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/wheel":
                    body["kind"] = "wheel"
                    _commands.put(body)
                    self._send(200, "text/plain", b"ok")
                    return
                if self.path == "/click":
                    body["kind"] = "click"
                elif self.path == "/key":
                    body["kind"] = "key"
                else:
                    self._send(404, "text/plain", b"nope")
                    return
                # клик или клавиша: ждём, пока главный тик применит событие и снимет
                # обновлённый кадр, и отвечаем им — браузеру не нужен второй round-trip
                with _frame_ready:
                    start = _state.get("frame_id", 0)
                    _commands.put(body)
                    deadline = time.monotonic() + 0.35
                    while _state.get("frame_id", 0) <= start:
                        left = deadline - time.monotonic()
                        if left <= 0:
                            break
                        _frame_ready.wait(timeout=left)
                self._send_frame()
            except (ValueError, KeyError):
                self._send(400, "text/plain", b"bad")

    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)  # noqa: S104 — песочница специально для браузера
    threading.Thread(target=server.serve_forever, daemon=True).start()


def main() -> int:
    seed_calendar()
    serve()

    from PySide6.QtCore import QTimer

    from govorilka.qt import app as app_module

    original_create_engine = app_module.create_engine

    def patched_create_engine(backend, strict: bool = False):  # noqa: ANN001, ANN202
        engine = original_create_engine(backend, strict)

        def installed() -> None:
            roots = engine.rootObjects()
            if roots:
                _state["root"] = roots[0]
                render_loop()  # внутри ставит свой таймер кадров и разбора команд

        QTimer.singleShot(0, installed)
        return engine

    app_module.create_engine = patched_create_engine  # type: ignore[assignment]
    return app_module.run()


if __name__ == "__main__":
    sys.exit(main())
