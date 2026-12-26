import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs
import QtQuick.Window

// Главное окно Говорилки.
// Слева — пульт записи: большая кнопка, таймер, уровень звука, источники, отправка разговора нейросети.
// Справа — лента транскрипта. Сверху — плавающая шапка с темой созвона.
ApplicationWindow {
    id: window
    width: 1120
    height: 740
    minimumWidth: 900
    minimumHeight: 700   // ниже пульт записи не помещается целиком
    visible: true
    title: "Говорилка"
    color: Theme.bg

    readonly property string phase: backend.state
    readonly property bool live: phase === "recording" || phase === "paused"
    onLiveChanged: if (live) panel = "feed"   // живая транскрипция: при начале записи открываем ленту реплик
    readonly property bool idle: phase === "idle"
    readonly property var opts: backend.settings
    readonly property string markKeys: Qt.platform.os === "osx" ? "Ctrl+Shift+M" : "Ctrl+M"

    Binding { target: Theme; property: "mode"; value: window.opts.theme }
    Binding { target: Theme; property: "reduceMotion"; value: window.opts.reduce_motion }

    function stateLabel() {
        return { idle: "Готов", starting: "Запуск…", recording: "Идёт запись", paused: "Пауза",
                 stopping: "Сохраняю…", file: "Расшифровка" }[phase] || ""
    }
    function stateTint() {
        // готов — зелёный, запись — красный, пауза — янтарный, всё «в процессе» — акцентный
        return phase === "recording" ? Theme.record : phase === "paused" ? Theme.pause
             : phase === "idle" ? Theme.success : Theme.accent
    }
    // «Окно» из кругового меню и трея: вернуть окно, даже если оно свёрнуто или закрыто другими программами.
    // show() свёрнутое окно не разворачивает — поэтому разворачиваем явно, в том же виде, в каком его свернули.
    property bool wasMaximized: false
    onVisibilityChanged: (mode) => { if (mode === Window.Maximized || mode === Window.Windowed) wasMaximized = mode === Window.Maximized }
    QtObject {   // состояние подсказок в звонке для кнопки в шапке
        id: hints
        readonly property bool on: window.opts.assistant_enabled === true
        readonly property bool api: window.opts.assistant_source === "api"
        readonly property var model: backend.summaryModel
        readonly property bool downloading: backend.llmDownloading === hints.model.key
        readonly property bool ready: hints.api ? backend.assistantKeySaved : hints.model.downloaded === true
        readonly property string statusLine: {
            if (window.live && hints.on && backend.assistantNote !== "")
                return backend.assistantNote
            if (hints.api)
                return backend.assistantKeySaved ? "Отвечает нейросеть в интернете: " + window.presetLabel(window.opts.assistant_api_preset)
                                                 : "Нейросеть в интернете: ключ ещё не сохранён — нажмите «Настроить»"
            if (hints.downloading)
                return "Скачиваю " + hints.model.title + ": " + Math.round(backend.llmDownloadFraction * 100) + "%"
            if (hints.model.downloaded !== true)
                return "Отвечает " + hints.model.title + " на этом компьютере. Её нужно один раз скачать (" + (hints.model.sizeMb / 1024).toFixed(1).replace(".", ",") + " ГБ)"
            return "Отвечает " + hints.model.title + " на этом компьютере, без интернета"
        }
    }
    function presetLabel(id) {   // название провайдера API для блока подсказок
        const preset = backend.apiPresets.find(p => p.id === id)
        return preset ? preset.label : "свой адрес"
    }
    function showWindow() {
        backend.setTrayMode(false)   // Mac: вернуть значок в Dock
        if (window.visibility === Window.Minimized || !window.visible)
            window.wasMaximized ? window.showMaximized() : window.showNormal()
        window.raise()
        window.requestActivate()
        backend.bringToFront(window)   // Windows не всегда отдаёт фокус по просьбе: дожимаем системным вызовом
    }

    // вернулись из «Системных настроек» — сразу обновляем зелёные и красные кружки разрешений
    onActiveChanged: if (active && backend.accessAvailable) backend.refreshAccess()

    onClosing: (close) => {
        if (backend.trayAvailable && !backend.quitting) {   // Говорилка уходит в трей и продолжает слушать горячую клавишу
            close.accepted = false
            window.hide()
            backend.setTrayMode(true)   // Mac: без значка в Dock, пока окно спрятано
            backend.noteHiddenToTray()
        } else if (backend.quitting) {
            // выход уже идёт (Cmd+Q, «Выйти» в трее): просто даём окну закрыться, второй выход не начинаем
        } else {
            // трея нет (например, GNOME без индикаторов): окно некуда прятать, иначе программа осталась бы
            // невидимой, но живой. Закрываем по-настоящему и выходим.
            backend.quit()
        }
    }

    property string panel: "feed"   // правая панель: «Разговор», «Итоги» или «Поиск»

    Backdrop { anchors.fill: parent }

    // ---------- шапка-остров ----------
    Rectangle {
        id: topBar
        anchors { top: parent.top; left: parent.left; right: parent.right; margins: 16 }
        height: 60
        radius: 30
        color: Theme.shell
        border.color: Theme.shellLine

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 14
            anchors.rightMargin: 10
            spacing: 12

            Rectangle {   // знак приложения
                Layout.preferredWidth: 34; Layout.preferredHeight: 34
                radius: 11
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0; color: Theme.accentA }
                    GradientStop { position: 1; color: Theme.accentB }
                }
                Icon { anchors.centerIn: parent; name: "wave"; size: 20; color: "#FFFFFF" }
            }
            Text {
                text: "Говорилка"
                font.pixelSize: 16
                font.weight: Font.Bold
                font.letterSpacing: -0.3
                color: Theme.text
            }
            Eyebrow {
                Layout.minimumWidth: 116   // подпись состояния меняет длину — поле темы рядом не прыгает
                text: window.stateLabel()
                tint: window.stateTint()
                dot: true
                pulse: window.phase === "recording" || window.phase === "starting" || window.phase === "stopping" || window.phase === "file"
            }

            Item {   // кольцо загрузки моделей: появляется, пока они качаются или грузятся в память
                id: loadIndicator
                visible: backend.loading && !backend.installing   // качается обновление: процент уже в плашке, это не модели
                Layout.preferredWidth: visible ? loadRow.implicitWidth : 0
                Layout.preferredHeight: 26
                opacity: visible ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: Theme.base } }
                Row {
                    id: loadRow
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 8
                    LoadRing { fraction: backend.loadFraction; anchors.verticalCenter: parent.verticalCenter }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: backend.loadFraction >= 0 ? "Модели " + Math.round(backend.loadFraction * 100) + "%" : "Загружаю модели"
                        font.pixelSize: 12
                        font.features: { "tnum": 1 }
                        color: Theme.textSecondary
                    }
                }
                HoverHandler { id: loadHover }
                Tip {
                    shown: loadHover.hovered
                    text: backend.loadFraction >= 0
                          ? "Первый запуск: скачиваются модели распознавания речи (около 880 МБ). Это один раз, дальше всё работает без интернета"
                          : "Модели загружаются в память: несколько секунд"
                }
            }
            Rectangle {   // тема созвона
                Layout.fillWidth: true
                Layout.leftMargin: 10
                Layout.preferredHeight: 40
                radius: 20
                color: titleField.activeFocus ? Theme.core : "transparent"
                border.color: titleField.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.5) : "transparent"
                Behavior on color { ColorAnimation { duration: Theme.base } }
                Icon { x: 14; anchors.verticalCenter: parent.verticalCenter; name: "edit"; size: 15; color: Theme.textTertiary }
                TextField {
                    id: titleField
                    anchors.fill: parent
                    leftPadding: 38
                    rightPadding: 14
                    enabled: window.idle
                    placeholderText: window.live ? (backend.transcriptTitle || "Без темы") : "Тема созвона — попадёт в имя файла"
                    placeholderTextColor: Theme.textTertiary
                    color: Theme.text
                    font.pixelSize: Theme.fontBody
                    background: Item {}
                    selectByMouse: true
                    Accessible.name: "Тема созвона"
                    onAccepted: if (window.idle && backend.screenPickerNeeded) screenPicker.ask()
                                else if (window.idle) backend.toggleRecording(text)
                }
            }

            // этап 1: индикатор голосовых команд «Вокс» — виден, пока функция включена; клик открывает настройки
            Rectangle {
                visible: window.opts.voice_commands_enabled === true
                implicitHeight: 34
                implicitWidth: voxPillRow.implicitWidth + 24
                radius: 17
                color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, Theme.dark ? 0.16 : 0.10)
                border.color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.5)
                Accessible.name: "Голосовые команды «Вокс» включены"
                Row {
                    id: voxPillRow
                    anchors.centerIn: parent
                    spacing: 7
                    Rectangle {
                        width: 7; height: 7; radius: 3.5
                        anchors.verticalCenter: parent.verticalCenter
                        color: window.live ? Theme.success : Theme.textSecondary
                    }
                    Text { text: "Вокс слушает"; font.pixelSize: 13; color: Theme.text; anchors.verticalCenter: parent.verticalCenter }
                }
                MouseArea {
                    id: voxMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: settingsWindow.openAt("dictation")
                }
                Tip {
                    shown: voxMouse.hovered === true
                    text: "Голосовые команды «Вокс» включены: скажите «Вокс, отметка», «Вокс, запиши задачу: …» или «Вокс, что решили?» своему микрофону. Служебные фразы в транскрипт не попадают"
                }
            }

            // подсказки в звонке — своя кнопка в шапке: включаются и во время записи, видно, готова ли модель
            AbstractButton {
                id: hintsButton
                implicitHeight: 34
                implicitWidth: hintsRow.implicitWidth + 24
                hoverEnabled: true
                focusPolicy: Qt.TabFocus
                Accessible.name: "Подсказки в звонке"
                onClicked: hintsPopup.opened ? hintsPopup.close() : hintsPopup.open()
                background: Rectangle {
                    radius: 17
                    color: hints.on ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, Theme.dark ? 0.16 : 0.10)
                                    : hintsButton.hovered ? Theme.hover : "transparent"
                    border.color: hints.on ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.5) : Theme.shellLine
                }
                contentItem: Item {
                    Row {
                        id: hintsRow
                        anchors.centerIn: parent
                        spacing: 7
                        Icon { name: "sparkle"; size: 15; color: hints.on ? Theme.accent : Theme.textSecondary; anchors.verticalCenter: parent.verticalCenter }
                        Text { text: "Подсказки"; font.pixelSize: 13; color: Theme.text; anchors.verticalCenter: parent.verticalCenter }
                        Rectangle {   // зелёная — готовы, оранжевая — включены, но модели или ключа ещё нет
                            visible: hints.on
                            width: 7; height: 7; radius: 3.5
                            anchors.verticalCenter: parent.verticalCenter
                            color: backend.assistantPhase === "error" ? Theme.danger : hints.ready ? Theme.success : Theme.pause
                        }
                    }
                }
                Tip { shown: hintsButton.hovered && !hintsPopup.opened; text: "Подсказки в звонке: нейросеть отвечает на вопросы собеседника в окне, которого не видно при демонстрации экрана" }

                Popup {
                    id: hintsPopup
                    objectName: "hintsPopup"
                    y: hintsButton.height + 8
                    x: Math.min(0, hintsButton.width - width)
                    width: 340
                    padding: 16
                    background: Rectangle { radius: 18; color: Theme.coreRaised; border.color: Theme.shellLine }
                    contentItem: ColumnLayout {
                        spacing: 8
                        ToggleRow {
                            title: "Подсказки в звонке"
                            hint: "Собеседник задал вопрос — в отдельном окне появляется ответ. Окно не видно при демонстрации экрана"
                            checked: hints.on
                            onToggled: (v) => { backend.setOption("assistant_enabled", v); if (v) backend.setAssistantHidden(false) }
                        }
                        Text {
                            Layout.fillWidth: true
                            wrapMode: Text.WordWrap
                            text: hints.statusLine
                            font.pixelSize: 12
                            color: backend.assistantPhase === "error" ? Theme.danger : hints.ready ? Theme.textSecondary : Theme.pause
                        }
                        Flow {
                            Layout.fillWidth: true
                            spacing: 6
                            PillButton {
                                visible: !hints.api && hints.model.downloaded !== true && !hints.downloading
                                enabled: backend.llmDownloading === "" && hints.model.fit !== "no"
                                text: "Скачать модель"
                                iconName: "save"
                                implicitHeight: 32
                                tip: "Скачать " + hints.model.title + " заранее, чтобы подсказки начались сразу"
                                onClicked: backend.downloadLlm(hints.model.key)
                            }
                            PillButton {
                                visible: hints.downloading
                                text: "Отменить загрузку"
                                implicitHeight: 32
                                tip: "Скачанное останется: следующая загрузка продолжится с того же места"
                                onClicked: backend.cancelLlmDownload()
                            }
                            PillButton {
                                visible: window.live && hints.on && backend.assistantHidden
                                text: "Показать окно"
                                iconName: "window"
                                implicitHeight: 32
                                onClicked: backend.setAssistantHidden(false)
                            }
                            PillButton {
                                text: "Настроить"
                                iconName: "settings"
                                implicitHeight: 32
                                tip: "Модель на компьютере или API, что нейросети знать о вас"
                                onClicked: { hintsPopup.close(); settingsWindow.openAt("assistant") }
                            }
                        }
                    }
                }
            }
            IconButton {
                iconName: "mic"
                iconColor: backend.voxState !== "" ? Theme.accent : Theme.textSecondary
                tip: backend.voxState === "listening" ? "Вокс слушает: скажите команду и нажмите ещё раз, чтобы выполнить"
                     : backend.voxState === "working" ? "Вокс выполняет команду…"
                     : "Вокс — голосовой ассистент: «начни запись», «сделай итоги», «что мы решили про…»"
                onClicked: backend.toggleVox()
            }
            // этап 3: быстрый доступ к терминам проекта перед звонком — кнопка в шапке (высота пульта не растёт)
            IconButton {
                visible: window.idle
                iconName: "edit"
                Accessible.name: "Термины проекта"
                tip: "Термины проекта: Говорилка будет править услышанные варианты в эти написания сама («ютрек» → «YouTrack») и подскажет их модели итогов"
                onClicked: glossaryPopup.open()
                Popup {
                    id: glossaryPopup
                    y: parent.height + 8
                    x: parent.width - width
                    width: 330
                    padding: 12
                    modal: false
                    onOpened: glossaryQuick.text = window.opts.project_glossary || ""
                    background: Rectangle { radius: 14; color: Theme.shell; border.color: Theme.shellLine }
                    contentItem: ColumnLayout {
                        spacing: 10
                        Text {
                            Layout.fillWidth: true
                            wrapMode: Text.WordWrap
                            text: "Термины проекта через запятую. Действуют со следующей записи; подробный импорт из файла — в настройках, раздел «Диктовка»."
                            font.pixelSize: 12
                            color: Theme.textSecondary
                        }
                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: 38
                            radius: 12
                            color: Theme.core
                            border.color: glossaryQuick.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
                            TextField {
                                id: glossaryQuick
                                anchors.fill: parent
                                leftPadding: 12
                                color: Theme.text
                                placeholderText: "Р7-Офис, TestIT, YouTrack…"
                                placeholderTextColor: Theme.textTertiary
                                font.pixelSize: 13
                                selectByMouse: true
                                background: Item {}
                                onAccepted: { backend.setOption("project_glossary", text); glossaryPopup.close() }
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            Item { Layout.fillWidth: true }
                            PillButton { text: "Отмена"; onClicked: glossaryPopup.close() }
                            PillButton {
                                text: "Применить"; iconName: "check"; variant: "primary"
                                onClicked: { backend.setOption("project_glossary", glossaryQuick.text); glossaryPopup.close() }
                            }
                        }
                    }
                }
            }
            IconButton { iconName: "open"; tip: "Расшифровать аудио или видео"; onClicked: openDialog.open(); enabled: window.idle }
            IconButton { iconName: "folder"; tip: "Папка с транскриптами"; onClicked: backend.openFolder() }
            IconButton { iconName: "settings"; tip: "Настройки"; onClicked: settingsWindow.open() }
        }
    }

    // ---------- плашка обновления ----------
    Rectangle {
        id: updateBar
        readonly property bool shown: backend.updateInfo.available === true
        visible: shown
        anchors { top: topBar.bottom; left: parent.left; right: parent.right; leftMargin: 16; rightMargin: 16; topMargin: 10 }
        height: shown ? (backend.installError !== "" ? 58 : 46) : 0
        radius: 16
        color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, Theme.dark ? 0.14 : 0.10)
        border.color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.4)
        Accessible.role: Accessible.AlertMessage
        Accessible.name: "Доступна версия " + backend.updateInfo.version
        RowLayout {
            anchors { fill: parent; leftMargin: 16; rightMargin: 8 }
            spacing: 8
            Icon { name: "bolt"; size: 17; color: Theme.accent; Layout.alignment: Qt.AlignVCenter }
            Text {
                Layout.fillWidth: true
                text: backend.installError !== "" ? backend.installError
                      : "Вышла версия " + backend.updateInfo.version + (backend.updateInfo.sizeMb ? " (" + backend.updateInfo.sizeMb + " МБ)" : "")
                elide: Text.ElideRight
                maximumLineCount: 2
                wrapMode: backend.installError !== "" ? Text.WordWrap : Text.NoWrap
                font.pixelSize: 13
                font.weight: Font.DemiBold
                color: backend.installError !== "" ? Theme.danger : Theme.text
            }
            LoadRing { visible: backend.installing; fraction: backend.loadFraction; size: 20; Layout.alignment: Qt.AlignVCenter }
            Text {
                visible: backend.installing
                text: backend.loadFraction >= 0 ? Math.round(backend.loadFraction * 100) + "%" : "проверяю…"
                font.pixelSize: 12
                font.features: { "tnum": 1 }
                color: Theme.textSecondary
            }
            PillButton { text: "Описание"; implicitHeight: 32; visible: !backend.installing; tip: "Открыть страницу релиза на GitHub"; onClicked: backend.openReleasePage() }
            PillButton {
                text: backend.installing ? "Устанавливаю…" : backend.installError !== "" ? "Скачать вручную" : backend.canInstallUpdate ? "Установить" : "Скачать"
                implicitHeight: 32
                variant: "primary"
                enabled: !backend.installing
                tip: backend.canInstallUpdate ? "Скачать новую версию, проверить и заменить ею программу. Говорилка перезапустится сама"
                                              : "Скачать новую версию: закройте Говорилку и запустите скачанный файл"
                onClicked: backend.installError !== "" ? backend.downloadUpdate() : backend.installUpdate()
            }
            IconButton { iconName: "close"; size: 30; visible: !backend.installing; tip: "Напомнить позже: плашка скроется до следующего запуска"; onClicked: backend.dismissUpdate() }
        }
    }

    // ---------- карточка ответа Vox (волна 2, Q5) ----------
    Rectangle {
        visible: (backend.voxAnswer || "") !== ""
        anchors { top: updateBar.shown ? updateBar.bottom : topBar.bottom; left: parent.left; right: parent.right; leftMargin: 16; rightMargin: 16; topMargin: 10 }
        z: 5
        implicitHeight: voxRow.implicitHeight + 16
        radius: Theme.radiusCore
        color: Theme.core
        border.color: Theme.accent

        RowLayout {
            id: voxRow
            anchors.fill: parent
            anchors.margins: 8
            anchors.leftMargin: 14
            anchors.rightMargin: 6
            spacing: 10

            Icon { name: "sparkle"; size: 17; color: Theme.accent; Layout.alignment: Qt.AlignTop }
            Text {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                maximumLineCount: 6
                elide: Text.ElideRight
                text: backend.voxAnswer || ""
                font.pixelSize: Theme.fontBody
                color: Theme.text
            }
            IconButton { iconName: "close"; size: 30; tip: "Скрыть ответ"; onClicked: backend.clearVox() }
        }
    }

    // ---------- тело ----------
    RowLayout {
        anchors { top: updateBar.shown ? updateBar.bottom : topBar.bottom; left: parent.left; right: parent.right; bottom: parent.bottom; margins: 16; topMargin: 14 }
        spacing: Theme.gap

        // ===== пульт записи =====
        Bezel {
            Layout.preferredWidth: 332
            Layout.fillHeight: true

            // на невысоком окне (или с плашкой обновления, или с более широкими шрифтами Mac) пульт прокручивается,
            // а не обрезается снизу; когда помещается, прокрутки нет
            Flickable {
                id: deck
                objectName: "deck"
                anchors.fill: parent
                anchors.margins: 20
                contentWidth: width
                contentHeight: deckColumn.height
                interactive: deckColumn.implicitHeight > height + 1
                boundsBehavior: Flickable.StopAtBounds
                clip: interactive
                ScrollBar.vertical: ScrollBar { policy: deck.interactive ? ScrollBar.AsNeeded : ScrollBar.AlwaysOff }

                ColumnLayout {
                    id: deckColumn
                    objectName: "deckColumn"
                    width: deck.width
                    height: Math.max(deck.height, implicitHeight)
                    spacing: 0

                    RecordButton {
                        id: recordButton
                        diameter: window.height < 780 ? 80 : 100   // на невысоком окне пульт целиком, без обрезанного низа
                        Layout.alignment: Qt.AlignHCenter
                        Layout.topMargin: 2
                        phase: window.phase
                        level: Math.max(backend.micLevel, backend.systemLevel)
                        enabled: window.idle || window.live
                        // M1 шаг 4: при включённой записи экрана сначала пикер экрана; отмена = только звук
                        onClicked: {
                            if (window.idle && backend.screenPickerNeeded) screenPicker.ask()
                            else backend.toggleRecording(titleField.text)
                        }
                    }

                    Text {
                        Layout.alignment: Qt.AlignHCenter
                        text: backend.elapsed
                        font.pixelSize: 34
                        font.weight: Font.DemiBold
                        font.letterSpacing: -1
                        font.features: { "tnum": 1 }
                        color: window.live ? Theme.text : Theme.textTertiary
                        Behavior on color { ColorAnimation { duration: Theme.base } }
                    }
                    Text {   // волна 0 шаг 3 / LT-1 шаг 0: медиана задержек «сказал → текст» по последним фразам; пока неизвестна — не показываем
                        Layout.alignment: Qt.AlignHCenter
                        visible: window.live && backend.recognitionLatency >= 0
                        text: "текст через ~" + backend.recognitionLatency.toFixed(1).replace(".", ",") + " с (медиана)"
                        font.pixelSize: 13
                        color: Theme.textTertiary
                    }
                    Text {
                        Layout.fillWidth: true
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.WordWrap
                        text: window.live ? (window.phase === "paused" ? "Пауза — звук не пишется" : "Говорите — текст появится справа")
                                          : window.phase === "file" ? "Расшифровываю файл…" : "Нажмите, чтобы начать"
                        font.pixelSize: 13
                        color: Theme.textSecondary
                    }

                    RowLayout {   // пауза и отметка появляются вместе с записью
                        Layout.fillWidth: true
                        Layout.topMargin: 10
                        spacing: 8
                        // не выключаем, а приглушаем: подсказка при наведении объясняет, что это и когда работает
                        opacity: window.live ? 1 : 0.45
                        Behavior on opacity { NumberAnimation { duration: Theme.base } }
                        PillButton {
                            Layout.fillWidth: true
                            text: window.phase === "paused" ? "Продолжить" : "Пауза"
                            iconName: window.phase === "paused" ? "play" : "pause"
                            tip: window.phase === "paused" ? "Продолжить запись с того же места" : "Поставить запись на паузу: звук не пишется, пока не продолжите"
                            onClicked: backend.togglePause()
                        }
                        PillButton {
                            Layout.fillWidth: true
                            text: "Отметка"
                            iconName: "star"
                            tip: "Отметить важный момент. В тексте и в файле появится звёздочка со временем, чтобы потом быстро найти это место. Горячая клавиша " + (Qt.platform.os === "osx" ? "⌘⇧M" : "Ctrl+M")
                            onClicked: backend.addMark()
                        }
                    }

                    Rectangle { Layout.fillWidth: true; Layout.topMargin: 8; Layout.bottomMargin: 6; height: 1; color: Theme.hairline }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 18
                        LevelBars { label: "Я"; iconName: "mic"; tint: Theme.me; level: backend.micLevel; Layout.fillWidth: true }
                        LevelBars { label: "Собеседники"; iconName: "speaker"; tint: Theme.others[0]; level: backend.systemLevel; Layout.fillWidth: true }
                    }

                    Flow {
                        Layout.fillWidth: true
                        Layout.topMargin: 8
                        spacing: 7
                        // чипы-источники действуют до записи; «Экран» (M1 шаг 6, FR-13) — ещё и во время неё:
                        // выключить видео можно сразу (AC-13.2), включить — со следующей записи
                        ChipToggle { enabled: window.idle; text: "Микрофон"; iconName: "mic"; checked: window.opts.capture_mic; onToggled: backend.setOption("capture_mic", checked); tip: "Записывать ваш микрофон — реплики «Я»" }
                        ChipToggle { enabled: window.idle; text: "Звук компьютера"; iconName: "speaker"; checked: window.opts.capture_system; onToggled: backend.setOption("capture_system", checked); tip: "Записывать звук компьютера — голоса собеседников из Zoom, Телемоста, Teams" }
                        ChipToggle { enabled: window.idle; text: "Без эха"; iconName: "echo"; checked: window.opts.echo_filter; onToggled: backend.setOption("echo_filter", checked); tip: "Убирать из микрофона звук колонок, чтобы собеседники не попадали в «Я». В наушниках можно выключить" }
                        ChipToggle { enabled: window.idle; text: "Голоса"; iconName: "people"; checked: window.opts.split_speakers; onToggled: backend.setOption("split_speakers", checked); tip: "Различать собеседников по голосу: «Собеседник 1», «Собеседник 2»…" }
                        ChipToggle { enabled: window.idle; text: "Перевод"; iconName: "translate"; checked: window.opts.translate_enabled; onToggled: backend.setOption("translate_enabled", checked); tip: "Живой перевод реплик второй строкой в ленте. Направление и движок (на компьютере или облачно по ключу) — в настройках" }
                        ChipToggle { enabled: window.idle || window.live; text: "Экран"; iconName: "window"; checked: window.opts.record_screen; onToggled: backend.setOption("record_screen", checked); tip: "Писать экран в видео рядом с расшифровкой. Во время записи выключение остановит видео сразу, включение подействует со следующей записи" }
                    }

                    Item { Layout.fillHeight: true }

                    Text {
                        Layout.fillWidth: true
                        Layout.bottomMargin: 4
                        Layout.topMargin: 4
                        text: backend.statusText
                        wrapMode: Text.Wrap          // статус целиком, в две-три строки, а не обрезанный многоточием
                        maximumLineCount: 3
                        elide: Text.ElideRight
                        lineHeight: 1.15
                        font.pixelSize: 12
                        color: Theme.textTertiary
                        HoverHandler { id: statusHover }
                        ToolTip.visible: statusHover.hovered && truncated
                        ToolTip.text: backend.statusText
                        ToolTip.delay: 300
                    }

                    // отправка нейросети и выбор, какой: все варианты в списке по стрелке, а не в ленте, где видно три
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6
                        PillButton {   // обычная кнопка, а не «премиум»: нейросеть выбирается стрелкой рядом
                            Layout.fillWidth: true
                            text: backend.aiTarget.id === "clipboard" ? "Скопировать для нейросети" : "Отправить в " + backend.aiTarget.name
                            tip: backend.aiTarget.id === "claude_code"
                                 ? "Открыть Claude Code с этим разговором и вашим запросом: итоги, задачи, письмо. Другую нейросеть выберите стрелкой справа"
                                 : backend.aiTarget.web
                                   ? "Скопировать разговор с вашим запросом и открыть " + backend.aiTarget.name + " — короткий разговор сразу окажется в поле ввода. Другую нейросеть выберите стрелкой справа"
                                   : "Скопировать разговор с вашим запросом, чтобы вставить в любую нейросеть. Другую выберите стрелкой справа"
                            onClicked: backend.sendToAi()
                        }
                        AbstractButton {
                            id: aiChooser
                            objectName: "aiChooser"
                            implicitWidth: 44
                            implicitHeight: 44
                            hoverEnabled: true
                            focusPolicy: Qt.TabFocus
                            Accessible.name: "Выбрать нейросеть"
                            onClicked: aiMenu.opened ? aiMenu.close() : aiMenu.open()
                            background: Rectangle {
                                radius: height / 2
                                color: aiChooser.down ? Theme.pressed : aiChooser.hovered ? Theme.hover : Theme.shell
                                border.color: aiChooser.visualFocus ? Theme.accent : Theme.shellLine
                            }
                            contentItem: Item {
                                Icon { anchors.centerIn: parent; name: "chevron"; size: 15; rotation: 90; color: Theme.textSecondary }
                            }
                            Tip { shown: (aiChooser.hovered || aiChooser.visualFocus) && !aiMenu.opened; text: "Куда отправить разговор: ChatGPT, Claude, Gemini, DeepSeek и другие" }

                            Popup {
                                id: aiMenu
                                objectName: "aiMenu"
                                y: -height - 8
                                x: aiChooser.width - width
                                width: 260
                                padding: 6
                                margins: 8
                                background: Rectangle { radius: 16; color: Theme.coreRaised; border.color: Theme.shellLine }  // плотный: сквозь список не просвечивают кнопки
                                contentItem: Column {
                                    spacing: 2
                                    Repeater {
                                        model: backend.aiChoices
                                        AbstractButton {
                                            id: choice
                                            required property var modelData
                                            readonly property bool chosen: backend.aiTarget.id === modelData.id
                                            width: 248
                                            height: 34
                                            hoverEnabled: true
                                            focusPolicy: Qt.TabFocus
                                            Accessible.name: modelData.label
                                            onClicked: { backend.setOption("ai_target", modelData.id); aiMenu.close() }
                                            Tip {
                                                shown: choice.hovered || choice.visualFocus
                                                text: choice.modelData.label + (choice.modelData.vpn ? ". Из России — только с VPN" : "")
                                            }
                                            background: Rectangle {
                                                radius: 10
                                                color: choice.chosen ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, Theme.dark ? 0.18 : 0.12)
                                                                     : choice.hovered || choice.visualFocus ? Theme.hover : "transparent"
                                            }
                                            contentItem: Item {
                                                Text {
                                                    anchors { left: parent.left; leftMargin: 10; right: mark.left; rightMargin: 6; verticalCenter: parent.verticalCenter }
                                                    elide: Text.ElideRight
                                                    text: (choice.modelData.id === "clipboard" ? "Только скопировать" : choice.modelData.label.split(" — ")[0])
                                                      + (choice.modelData.vpn ? " · с VPN" : "")
                                                    font.pixelSize: 13
                                                    font.weight: choice.chosen ? Font.DemiBold : Font.Normal
                                                    color: Theme.text
                                                }
                                                Icon {
                                                    id: mark
                                                    visible: choice.chosen
                                                    anchors { right: parent.right; rightMargin: 10; verticalCenter: parent.verticalCenter }
                                                    name: "check"
                                                    size: 14
                                                    color: Theme.accent
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    RowLayout {
                        Layout.alignment: Qt.AlignHCenter
                        Layout.topMargin: 10
                        spacing: 5
                        // на невысоком окне места нет: подсказку про клавиши даёт знакомство и пустая лента
                        visible: window.opts.hotkey_enabled && window.height >= 760
                        HoverHandler { id: keysHover }
                        Tip {
                            shown: keysHover.hovered
                            text: window.opts.hotkey_action === "record"
                                  ? "Зажмите эти клавиши и подержите полсекунды — запись начнётся или остановится. Работает из любой программы"
                                  : "Зажмите эти клавиши и подержите полсекунды — у курсора откроется круговое меню. Работает из любой программы"
                        }
                        Repeater {
                            model: String(window.opts.hotkeyLabel).split(" + ")
                            KeyCap { required property string modelData; text: modelData }
                        }
                        Text {
                            text: window.opts.hotkey_action === "record" ? "запись" : "меню"
                            font.pixelSize: 12
                            color: Theme.textTertiary
                            Layout.leftMargin: 3
                        }
                    }
                }
            }
        }

        // ===== транскрипт =====
        Bezel {
            Layout.fillWidth: true
            Layout.fillHeight: true

            ColumnLayout {
                anchors.fill: parent
                spacing: 0

                RowLayout {
                    Layout.fillWidth: true
                    Layout.leftMargin: 22
                    Layout.rightMargin: 12
                    Layout.topMargin: 14
                    Layout.bottomMargin: 10
                    spacing: 6
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 1
                        Row {   // вкладки: сам разговор, его итоги и поиск по прошлым созвонам
                            spacing: 6
                            ChipToggle { exclusive: true; text: "Разговор"; iconName: "people"; checked: window.panel === "feed"; onClicked: window.panel = "feed"; tip: "Реплики созвона" }
                            ChipToggle { exclusive: true; text: "Итоги"; iconName: "sparkle"; checked: window.panel === "summary"; onClicked: window.panel = "summary"; tip: "Кратко, решения, задачи и открытые вопросы: считает модель на этом компьютере" }
                            ChipToggle { exclusive: true; text: "Поиск"; iconName: "search"; checked: window.panel === "search"; onClicked: window.panel = "search"; tip: "Поиск по прошлым созвонам, запрос можно надиктовать" }
                            ChipToggle { exclusive: true; text: "Календарь"; iconName: "calendar"; checked: window.panel === "calendar"; onClicked: window.panel = "calendar"; tip: "Встречи рядом с разговором: хранятся на этом компьютере" }
                        }
                        Text {
                            Layout.fillWidth: true
                            text: backend.transcriptPath ? backend.transcriptPath.split(/[\\/]/).pop() : "Пока пусто"
                            elide: Text.ElideMiddle
                            font.pixelSize: Theme.fontMeta
                            color: Theme.textTertiary
                        }
                    }
                    IconButton { iconName: "copy"; tip: "Скопировать текст"; onClicked: backend.copyTranscript() }
                    IconButton { iconName: "save"; tip: "Сохранить как…"; onClicked: saveDialog.open() }
                    IconButton { iconName: "file"; tip: "Открыть файл транскрипта"; onClicked: backend.openTranscript() }
                }

                // полоса расшифровки файла
                Item {
                    Layout.fillWidth: true
                    Layout.preferredHeight: window.phase === "file" ? 46 : 0
                    clip: true
                    Behavior on Layout.preferredHeight { NumberAnimation { duration: Theme.base; easing.type: Easing.BezierSpline; easing.bezierCurve: Theme.easeOut } }
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 22
                        anchors.rightMargin: 14
                        spacing: 12
                        Text {
                            text: backend.fileName ? backend.fileName : "Готовлю файл…"
                            elide: Text.ElideMiddle
                            Layout.maximumWidth: 260
                            font.pixelSize: 13
                            color: Theme.textSecondary
                        }
                        Rectangle {
                            Layout.fillWidth: true
                            height: 6; radius: 3
                            color: Theme.hairline
                            Accessible.role: Accessible.ProgressBar
                            Accessible.name: "Расшифровка файла"
                            Accessible.description: Math.round(backend.fileProgress * 100) + " процентов"
                            Rectangle {
                                height: parent.height; radius: 3
                                width: parent.width * backend.fileProgress
                                gradient: Gradient {
                                    orientation: Gradient.Horizontal
                                    GradientStop { position: 0; color: Theme.accentA }
                                    GradientStop { position: 1; color: Theme.accentB }
                                }
                                Behavior on width { NumberAnimation { duration: 300; easing.type: Easing.OutCubic } }
                            }
                        }
                        Text {
                            text: Math.round(backend.fileProgress * 100) + "%"
                            font.pixelSize: 13
                            font.features: { "tnum": 1 }
                            color: Theme.textSecondary
                        }
                        IconButton { iconName: "close"; size: 30; tip: "Отменить"; onClicked: backend.cancelFile() }
                    }
                }

                Rectangle { Layout.fillWidth: true; height: 1; color: Theme.hairline }

                SummaryView {
                    visible: window.panel === "summary"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    onOpenSettings: settingsWindow.openAt("summary")
                }
                SearchPanel {
                    visible: window.panel === "search"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                }
                CalendarPanel {
                    visible: window.panel === "calendar"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                }
                RowLayout {   // волна 3 (Q4): смысловой фильтр ленты — решения, сроки, суммы
                    visible: window.panel === "feed"
                    Layout.fillWidth: true
                    Layout.leftMargin: 22
                    Layout.rightMargin: 12
                    Layout.topMargin: 8
                    Layout.bottomMargin: 8
                    spacing: 8
                    Text {
                        text: "Только:"
                        font.pixelSize: Theme.fontMeta
                        color: Theme.textTertiary
                    }
                    ChipToggle { exclusive: true; text: "Всё"; checked: backend.feedFilter === ""; onClicked: backend.setFeedFilter("") }
                    ChipToggle { exclusive: true; text: "Решения"; checked: backend.feedFilter === "decision"; onClicked: backend.setFeedFilter("decision") }
                    ChipToggle { exclusive: true; text: "Сроки"; checked: backend.feedFilter === "deadline"; onClicked: backend.setFeedFilter("deadline") }
                    ChipToggle { exclusive: true; text: "Суммы"; checked: backend.feedFilter === "money"; onClicked: backend.setFeedFilter("money") }
                    Item { Layout.fillWidth: true }
                }
                TranscriptView {
                    objectName: "feed"
                    visible: window.panel === "feed"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    model: backend.transcript
                    hotkeyLabel: window.opts.hotkey_enabled ? String(window.opts.hotkeyLabel) : ""
                    recording: window.live
                    onRenameRequested: (voiceId, name, tint) => renameSheet.ask(voiceId, name, tint)
                    onCopyRequested: (startRow, startPos, endRow, endPos) => backend.copySelection(startRow, startPos, endRow, endPos)
                    onCopyAllRequested: backend.copyTranscript()
                    onEditMarkRequested: (row, text) => markSheet.ask(row, text)
                    onEditSpeechRequested: (row, text) => speechSheet.ask(row, text)
                }
            }
        }
    }

    Toasts {
        id: toasts
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 30
    }

    // ---------- диалоги ----------
    FileDialog {
        id: openDialog
        title: "Аудио или видео для расшифровки"
        nameFilters: ["Аудио и видео (*.mp3 *.wav *.m4a *.ogg *.opus *.flac *.aac *.wma *.mp4 *.mkv *.mov *.webm *.avi *.wmv)", "Все файлы (*)"]
        onAccepted: backend.openFile(selectedFile)
    }
    FileDialog {
        id: saveDialog
        title: "Сохранить транскрипт"
        fileMode: FileDialog.SaveFile
        defaultSuffix: "md"
        nameFilters: ["Markdown (*.md)", "Markdown для Obsidian и Notion (*.md)", "Текст (*.txt)", "Word (*.docx)", "PDF (*.pdf)", "Пакет созвона (*.zip)", "Субтитры SRT (*.srt)", "Субтитры WebVTT (*.vtt)"]
        // расширение приводит программа к выбранному формату: «Word» без точки в имени — файл будет .docx
        onAccepted: backend.saveAs(selectedFile, selectedNameFilter)
    }

    PermissionSheet { id: permissionSheet }
    RenameSheet { id: renameSheet }
    MarkSheet { id: markSheet }
    EventSheet { id: eventSheet }
    // из разговора предложили встречу (дата, время, фраза) — открываем окно с уже подставленными полями
    Connections {
        target: backend
        function onMeetingProposal(dateText, timeText, title) { eventSheet.askProposal(dateText, timeText, title) }
    }
    SpeechSheet { id: speechSheet }
    // M1 шаг 7 (FR-9): рекордер экрана ждёт ответа — окно на экране, значит, диалог можно показать
    Popup {
        id: diskLowDialog
        objectName: "diskLowDialog"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: 430
        padding: 20
        background: Rectangle { radius: 18; color: Theme.coreRaised; border.color: Theme.shellLine }
        contentItem: ColumnLayout {
            spacing: 12
            Text {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: "На диске почти не осталось места"
                font.pixelSize: 16
                font.weight: Font.DemiBold
                color: Theme.text
            }
            Text {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: "Свободно около " + backend.diskLowFreeMb + " МБ. Освободите место и продолжите запись видео — или остановите видео: звук и транскрипт будут записываться дальше."
                font.pixelSize: 13
                color: Theme.textSecondary
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                Item { Layout.fillWidth: true }
                PillButton {
                    text: "Остановить видео"
                    variant: "danger"
                    implicitHeight: 38
                    onClicked: { backend.answerDiskLow(false); diskLowDialog.close() }
                }
                PillButton {
                    text: "Продолжить"
                    variant: "primary"
                    implicitHeight: 38
                    onClicked: { backend.answerDiskLow(true); diskLowDialog.close() }
                }
            }
        }
        onClosed: backend.answerDiskLow(false)  // закрыли не кнопкой — безопаснее остановить видео
    }
    ScreenPicker {
        id: screenPicker
        onChosen: (index, remember) => { backend.chooseScreen(index, remember); backend.toggleRecording(titleField.text) }
        onAudioOnly: { backend.cancelScreenPicker(); backend.toggleRecording(titleField.text) }
    }

    Onboarding { id: tour }
    FeatureGuide { id: featureGuide }
    // после обновления показываем, что нового: когда окно на экране и знакомство не открыто
    property bool whatsNewShown: false
    Timer {
        interval: 700
        repeat: true
        running: backend.whatsNewPending && !window.whatsNewShown
        onTriggered: if (window.visible && window.visibility !== Window.Minimized && !tour.opened && window.opts.tour_done) {
            window.whatsNewShown = true
            featureGuide.show("new")
        }
    }
    // знакомство — при первом запуске, как только окно действительно на экране. Раз в полсекунды проверяем, пока не
    // покажем: на Mac окно появляется позже, чем сработал бы разовый таймер, и знакомство терялось
    property bool tourShown: false
    Timer {
        interval: 500
        repeat: true
        running: !window.opts.tour_done && !window.tourShown
        onTriggered: if (window.visible && window.visibility !== Window.Minimized && !tour.opened) { window.tourShown = true; tour.begin() }
    }

    SettingsWindow { id: settingsWindow; onTourRequested: { window.showWindow(); tour.begin() } }
    RadialMenu { id: radial; practice: tour.opened }
    RecordingPill { mainHidden: !window.visible || window.visibility === Window.Minimized || !window.active }
    DictationPill {}
    AssistantPanel { live: window.live }

    Connections {
        target: backend
        function onToast(message, kind) { toasts.show(message, kind) }
        function onPermissionRequested(message, service, canReset) { permissionSheet.ask(message, service, canReset) }
        function onRadialRequested(x, y) { radial.popupAt(x, y) }
        function onHotkeyReleased() { radial.releaseHotkey() }
        function onWindowRequested() { window.showWindow() }
        function onSettingsRequested() { window.showWindow(); settingsWindow.open() }
        function onFeaturesRequested(mode) { window.showWindow(); featureGuide.show(mode) }
        function onTourRequested() { window.showWindow(); tour.begin() }
        function onDiskLowAsked(mb) { diskLowDialog.open() }  // M1 шаг 7 (FR-9): рекордер ждёт ответа
    }

    // на Mac эти сочетания — в строке меню (⌘, настройки, ⌘⇧M отметка, ⌘W спрятать окно): то же сочетание здесь
    // сделало бы его неоднозначным, и не сработало бы ни одно
    Shortcut { enabled: Qt.platform.os !== "osx"; sequences: ["Ctrl+,"]; onActivated: settingsWindow.open() }
    Shortcut { enabled: Qt.platform.os !== "osx"; sequences: [window.markKeys]; onActivated: backend.addMark() }
}
