# -*- mode: python ; coding: utf-8 -*-
# Сборка Говорилки: на Windows — один .exe, на macOS — Govorilka.app (потом упаковывается в .dmg),
# на Linux — один исполняемый файл (упаковывается в .tar.gz и .deb).
# Модели (GigaAM, Silero, wespeaker) в сборку не входят: приложение скачает их при первом запуске.
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
VERSION = os.environ.get("GOVORILKA_VERSION", "")  # из тега релиза; без него — пробная сборка
PLIST_VERSION = VERSION or "0.0.0"  # в Info.plist нужны цифры
MAC_ARCH = os.environ.get("GOVORILKA_ARCH", "arm64")  # arm64 — Apple Silicon, x86_64 — Intel
MAC_MIN_OS = "13.0" if MAC_ARCH == "x86_64" else "14.0"  # под onnxruntime для своей архитектуры

# номер версии из тега релиза: приложение узнаёт по нему, не вышла ли новая (govorilka/version.py)
with open("govorilka/_build_version.py", "w", encoding="utf-8") as _version_file:
    _version_file.write(f'VERSION = "{VERSION or "dev"}"\n')

datas = collect_data_files("onnx_asr")  # предобработчики звука в .onnx лежат внутри пакета
# livekit грузит нативную библиотеку WebRTC (эхоподавление) из своего пакета через importlib.resources
datas += collect_data_files("livekit", includes=["rtc/resources/*"])
# интерфейс: окна QML и иконки лежат рядом с кодом, из собранного приложения их читает Qt
datas += [("govorilka/qml", "govorilka/qml"), ("govorilka/assets", "govorilka/assets"), ("govorilka/data", "govorilka/data")]


def qt_qml_modules():
    """Модули QML, которые нужны нашим окнам. PyInstaller сам по QML-файлам их не находит."""
    import PySide6
    from PySide6.QtCore import QLibraryInfo

    # на Windows это PySide6/qml, на Mac — PySide6/Qt/qml: спрашиваем у самого Qt
    package = os.path.dirname(PySide6.__file__)
    base = QLibraryInfo.path(QLibraryInfo.LibraryPath.QmlImportsPath)
    # QtMultimedia — плеер записанного видео в ленте (M2 шаг 2): без этого папка плагин QML в сборку не попадёт
    wanted = ["QtQml", "QtQuick/Window", "QtQuick/Layouts", "QtQuick/Shapes", "QtQuick/Effects", "QtQuick/Dialogs",
              "QtQuick/Templates", "QtQuick/Controls/Basic", "QtQuick/Controls/impl", "QtMultimedia"]
    found = []
    for module in wanted:
        folder = os.path.join(base, *module.split("/"))
        if not os.path.isdir(folder):
            continue
        for root, _dirs, files in os.walk(folder):
            for name in files:
                found.append((os.path.join(root, name), os.path.join("PySide6", os.path.relpath(root, package))))
    for top in ("QtQuick", "QtQuick/Controls"):  # файлы верхнего уровня (qmldir, плагин), без вложенных стилей
        folder = os.path.join(base, *top.split("/"))
        for name in os.listdir(folder):
            full = os.path.join(folder, name)
            if os.path.isfile(full):
                found.append((full, os.path.join("PySide6", os.path.relpath(folder, package))))
    return found


qml_files = qt_qml_modules()
# .dll/.dylib плагинов QML — бинарные файлы (на Mac их надо подписывать), остальное — данные
binaries_qml = [item for item in qml_files if item[0].lower().endswith((".dll", ".dylib", ".so"))]
datas += [item for item in qml_files if item not in binaries_qml]
# onnx_asr и huggingface_hub при импорте читают версии пакетов через importlib.metadata
for package in ("onnx-asr", "onnxruntime", "huggingface_hub", "numpy"):
    datas += copy_metadata(package)
# библиотеку WebRTC кладём как бинарный файл: на Mac только так она попадает под подпись приложения
binaries = collect_dynamic_libs("livekit") + binaries_qml
if IS_MAC:
    binaries.append(("bin/govorilka-audiotap", "bin"))  # Swift-помощник, собирается заранее

a = Analysis(
    ["run_govorilka.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    # модули, которые грузятся лениво внутри функций, — PyInstaller сам их не видит
    hiddenimports=[
        {"darwin": "govorilka.audio_mac", "win32": "govorilka.audio_windows"}.get(sys.platform, "govorilka.audio_linux"),
        *(["govorilka.win_devices"] if IS_WIN else []),
        "govorilka.selftest",
        "av",
        "onnxruntime",
        "onnx_asr",  # импорты внутри функций: модели грузятся только когда нужна запись
        "huggingface_hub",  # скачивание моделей из models.py
        "requests",  # голоса Piper из tts.py
        "certifi", "truststore",  # сертификаты из net.py: без них на Mac TLS не заработает
        "soxr",
        "pymorphy3",  # словарь русского языка: данные лежат в архиве govorilka/data/morph.tar.gz
        "dawg_python",
        "piper.voice",  # озвучка подсказок голосом (Piper)
        "livekit.rtc",
        "livekit.rtc.resources",
        "govorilka.qt.app",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        "PySide6.QtQuickControls2",
        "PySide6.QtSvg",
        "PySide6.QtWidgets",
        "PySide6.QtMultimedia",  # плеер видео (M2): Python его не импортирует — только QML, сам PyInstaller не догадается
    ],
    excludes=[
        "torch", "matplotlib", "IPython", "pytest", "tkinter", "PIL",
        # из Qt нам нужны QML, трей, SVG и Multimedia (плеер видео): остальное только раздувает приложение
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.Qt3DCore", "PySide6.QtCharts",
        "PySide6.QtDataVisualization", "PySide6.QtPdf", "PySide6.QtDesigner",
        "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtBluetooth", "PySide6.QtNetworkAuth",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

if IS_MAC:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="Govorilka",
        console=False,
        target_arch=MAC_ARCH,
        icon="govorilka/assets/icon.icns",
    )
    coll = COLLECT(exe, a.binaries, a.datas, name="Govorilka")
    app = BUNDLE(
        coll,
        name="Govorilka.app",
        icon="govorilka/assets/icon.icns",
        bundle_identifier="io.github.fedintsevqq.govorilka",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": "Говорилка",
            "CFBundleShortVersionString": PLIST_VERSION,
            "CFBundleVersion": PLIST_VERSION,
            "LSApplicationCategoryType": "public.app-category.productivity",
            "LSMinimumSystemVersion": MAC_MIN_OS,
            "NSHighResolutionCapable": True,
            "NSMicrophoneUsageDescription": "Говорилка записывает ваш голос, чтобы расшифровать созвон.",
            "NSAppleEventsUsageDescription": (
                "Говорилка открывает Терминал, чтобы передать транскрипт в Claude Code, и вставляет текст "
                "диктовки и разговор в окно нейросети."
            ),
            # Говорилка обычно свёрнута в строку меню, пока идёт звонок: macOS не должна усыплять её (App Nap) —
            # иначе горячая клавиша и диктовка срабатывали бы с опозданием, а распознавание отставало бы от речи
            "NSAppSleepDisabled": True,
            # MacBook Pro с двумя видеокартами: не держать мощную включённой всё время (батарея, шум)
            "NSSupportsAutomaticGraphicsSwitching": True,
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name="Govorilka",
        console=False,
        upx=False,
        icon="govorilka/assets/icon.ico",
    )
