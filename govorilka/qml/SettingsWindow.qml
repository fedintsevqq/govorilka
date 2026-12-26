import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs
import QtQuick.Window

// Настройки. Одно окно с карточками-разделами; «Сохранить» применяет всё сразу (клавиша, автозапуск, тема).
Window {
    id: win
    objectName: "settings"
    width: 640
    // на 13-дюймовом MacBook (около 800 точек по высоте, минус строка меню и Dock) окно в 780 уходило бы под Dock
    // вместе с кнопкой «Сохранить»
    height: Math.max(minimumHeight, Math.min(780, Screen.desktopAvailableHeight - 90))
    minimumWidth: 560
    minimumHeight: 520
    title: "Настройки — Говорилка"
    color: Theme.bg
    visible: false
    transientParent: null

    property var draft: ({})
    property var original: ({})
    // своя модель: проверенный ключ, открыта ли панель выбора, идёт ли проверка и её итог
    property string customKey: ""
    property bool customOpen: false
    property bool customChecking: false
    property string customMessage: ""
    property bool customOk: false
    Connections {
        target: backend
        function onCustomModelChecked(ok, message, key) {
            win.customChecking = false
            win.customOk = ok
            win.customMessage = message
            if (ok) {
                win.customKey = key
                win.setValue("model", key)
                win.customOpen = false
            }
        }
    }   // как было при открытии: сохраняем только то, что поменяли здесь
    property bool autostart: false
    property string hotkeyLabel: ""
    property string dictationLabel: ""
    property string dictationWarning: ""
    property string hotkeyWarning: ""
    readonly property bool hasDesktopApp: ["chatgpt", "claude", "claude_code"].indexOf(draft.ai_target) >= 0
    readonly property bool claudeCode: draft.ai_target === "claude_code"   // папка нужна только Claude Code
    signal tourRequested()

    function open() {
        draft = JSON.parse(JSON.stringify(backend.settings))
        original = JSON.parse(JSON.stringify(backend.settings))
        autostart = backend.autostart
        hotkeyLabel = draft.hotkeyLabel
        hotkeyWarning = ""
        dictationLabel = draft.dictationLabel
        dictationWarning = ""
        promptField.text = draft.claude_prompt
        profileField.text = draft.assistant_profile || ""
        apiUrlField.text = draft.assistant_api_url || ""
        apiModelField.text = draft.assistant_api_model || ""
        apiKeyField.text = ""
        apiBox.currentIndex = Math.max(0, backend.apiPresets.findIndex(p => p.id === draft.assistant_api_preset))
        folderField.text = draft.transcripts_dir
        participantsField.text = draft.participants || ""
        reminderTime.text = draft.reminder_time || ""
        claudeField.text = draft.claude_workdir
        customKey = backend.isCustomModel(draft.model) ? draft.model : ""
        customOpen = false
        customChecking = false
        customMessage = ""
        catalogList.expanded = false
        backend.refreshCatalog()
        aiBox.currentIndex = Math.max(0, aiBox.find(draft.ai_target))
        openBox.currentIndex = draft.ai_open_in === "browser" ? 1 : 0
        unloadBox.currentIndex = Math.max(0, [5, 10, 30, 0].indexOf(draft.unload_after_min))
        themeBox.currentIndex = ["system", "dark", "light"].indexOf(draft.theme)
        actionBox.currentIndex = draft.hotkey_action === "record" ? 1 : 0
        recordFpsBox.currentIndex = Math.max(0, [5, 15, 30].indexOf(draft.record_fps))
        recordResBox.currentIndex = Math.max(0, ["native", "1080", "720"].indexOf(draft.record_resolution || "native"))
        recordKeepBox.currentIndex = Math.max(0, [0, 30, 90, 365].indexOf(draft.record_keep_days ?? 365))
        glossaryList.reload()
        show()
        raise()
        requestActivate()
        backend.watchKeys("settings", true)
    }
    function setValue(name, value) { draft[name] = value; draftChanged() }
    // LT-2 (FR-T7): облачный перевод — только после предупреждения, один раз; дальше движок просто переключается
    function pickCloudEngine() {
        if (draft.translate_cloud_warned === true) setValue("translate_engine", "cloud")
        else cloudWarning.open()
    }

    Popup {   // предупреждение перед первым облачным переводом: текст реплик уйдёт провайдеру
        id: cloudWarning
        modal: true
        anchors.centerIn: parent
        width: Math.min(430, win.width - 48)
        padding: 18
        background: Rectangle { radius: 16; color: Theme.coreRaised; border.color: Theme.shellLine }
        contentItem: ColumnLayout {
            spacing: 12
            Text {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: "Облачный перевод отправляет текст ваших реплик провайдеру нейросети — тому же, что для подсказок в звонке. На этом компьютере текст не останется: перевод придёт из интернета и мгновенно появится в ленте.\n\nПродолжить с облачным движком?"
                font.pixelSize: 14
                color: Theme.text
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                PillButton { text: "Отмена"; implicitHeight: 36; onClicked: cloudWarning.close() }
                PillButton { text: "Продолжить"; implicitHeight: 36; onClicked: { cloudWarning.close(); win.setValue("translate_cloud_warned", true); win.setValue("translate_engine", "cloud") } }
            }
        }
    }

    // Напоминание о записи: время «10:00» и дни недели. Неверное время отбрасываем — поле возвращается к прежнему
    function normalizedTime(value) {
        var m = /^(\d{1,2}):(\d{2})$/.exec(String(value).trim())
        if (!m || Number(m[1]) > 23 || Number(m[2]) > 59) return null
        return ("0" + Number(m[1])).slice(-2) + ":" + ("0" + Number(m[2])).slice(-2)
    }
    function setReminderTime(value) {
        var text = String(value).trim()
        if (text === "") { setValue("reminder_time", ""); return }
        var normalized = normalizedTime(text)
        if (normalized === null) { reminderTime.text = draft.reminder_time || ""; return }
        setValue("reminder_time", normalized)
        reminderTime.text = normalized
    }
    function toggleReminderDay(day) {
        var days = draft.reminder_days || ""
        days = days.indexOf(day) >= 0 ? days.replace(day, "") : days + day
        setValue("reminder_days", days.split("").sort().join(""))
    }
    onClosing: backend.watchKeys("settings", false)
    onVisibleChanged: if (!visible) backend.watchKeys("settings", false)

    Backdrop { anchors.fill: parent }

    Connections {
        target: backend
        function onCapturedHotkey(chord, label, warning) {
            win.setValue("hotkey", chord)
            win.hotkeyLabel = label
            win.hotkeyWarning = warning
        }
        function onCapturedDictationHotkey(chord, label, warning) {
            win.setValue("dictation_hotkey", chord)
            win.dictationLabel = label
            win.dictationWarning = warning
        }
    }

    // ---------- поля ----------
    component FieldBox: Rectangle {
        id: box
        property alias text: input.text
        property alias placeholder: input.placeholderText
        property bool trailingButton: false
        signal browse()
        Layout.fillWidth: true
        implicitHeight: 42
        radius: 14
        color: Theme.core
        border.color: input.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
        TextField {
            id: input
            anchors.fill: parent
            anchors.rightMargin: box.trailingButton ? 40 : 0
            leftPadding: 14
            color: Theme.text
            placeholderTextColor: Theme.textTertiary
            font.pixelSize: 14
            selectByMouse: true
            background: Item {}
        }
        IconButton {
            visible: box.trailingButton
            iconName: "folder"
            size: 32
            anchors { right: parent.right; rightMargin: 5; verticalCenter: parent.verticalCenter }
            tip: "Выбрать папку"
            onClicked: box.browse()
        }
    }
    component ComboField: ComboBox {
        id: combo
        Layout.fillWidth: true
        implicitHeight: 42
        font.pixelSize: 14
        background: Rectangle {
            radius: 14
            color: Theme.core
            border.color: combo.visualFocus || combo.popup.visible ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
        }
        contentItem: Text {
            leftPadding: 14
            rightPadding: 40   // не заезжать под стрелку
            elide: Text.ElideRight
            verticalAlignment: Text.AlignVCenter
            text: combo.displayText
            font: combo.font
            color: Theme.text
        }
        indicator: Icon { x: combo.width - width - 14; y: (combo.height - height) / 2; name: "chevron"; size: 14; color: Theme.textTertiary; rotation: 90 }
        delegate: ItemDelegate {
            width: combo.width
            height: 38
            contentItem: Text { text: modelData.label !== undefined ? modelData.label : modelData; font.pixelSize: 14; color: Theme.text; verticalAlignment: Text.AlignVCenter }
            background: Rectangle { radius: 10; color: highlighted ? Theme.hover : "transparent" }
            highlighted: combo.highlightedIndex === index
        }
        popup: Popup {
            y: combo.height + 4
            width: combo.width
            implicitHeight: Math.min(contentItem.implicitHeight + 12, 280)
            padding: 6
            // список не уходит за край окна и под нижнюю панель с кнопками: если места снизу нет, он поднимается
            topMargin: 8
            bottomMargin: 84
            contentItem: ListView { clip: true; implicitHeight: contentHeight; model: combo.popup.visible ? combo.delegateModel : null; currentIndex: combo.highlightedIndex }
            background: Rectangle { radius: 16; color: Theme.coreRaised; border.color: Theme.shellLine }
        }
    }
    component Section: Bezel {
        id: sec
        property string heading: ""
        default property alias body: bodyColumn.data
        Layout.fillWidth: true
        implicitHeight: bodyColumn.implicitHeight + 64
        ColumnLayout {
            id: bodyColumn
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 20; topMargin: 16 }
            spacing: 10
            Eyebrow { text: sec.heading; tint: Theme.textTertiary }
        }
    }
    component StorageRow: RowLayout {   // куда скачиваются модели и сколько места заняли
        property string kind: "asr"
        Layout.fillWidth: true
        spacing: 8
        Text {
            Layout.fillWidth: true
            wrapMode: Text.WrapAnywhere
            text: "Папка моделей: " + (kind === "asr" ? backend.asrStorage : backend.llmStorage)
            font.pixelSize: 12
            color: Theme.textTertiary
        }
        PillButton { text: "Открыть папку"; implicitHeight: 30; tip: "Показать папку с моделями"; onClicked: backend.openStorage(parent.kind) }
    }
    component Label: Text { font.pixelSize: 13; font.weight: Font.Medium; color: Theme.textSecondary; Layout.topMargin: 4 }

    FolderDialog {
        id: folderDialog
        property var target
        onAccepted: if (target) target.text = selectedFolder.toString().replace(/^file:\/\/\//, "")
    }

    function showCatalog() { catalogList.expanded = true; scroll.contentItem.contentY = Math.max(0, catalogList.mapToItem(scroll.contentItem.contentItem, 0, 0).y - 60) }   // для снимков
    function openAt(section) {   // открыть настройки сразу на нужном разделе
        open()
        if (section === "summary") Qt.callLater(() => { scroll.contentItem.contentY = Math.max(0, summarySection.y - 12) })
        if (section === "assistant") Qt.callLater(() => { scroll.contentItem.contentY = Math.max(0, assistantSection.y - 12) })
        if (section === "dictation") Qt.callLater(() => { scroll.contentItem.contentY = Math.max(0, dictationSection.y - 12) })
    }
    function showAssistant() { scroll.contentItem.contentY = Math.max(0, assistantSection.y - 12) }   // для снимков
    function showUpdates() { scroll.contentItem.contentY = Math.max(0, updatesSection.y - 12) }   // для снимков интерфейса

    ScrollView {
        id: scroll
        anchors { fill: parent; bottomMargin: 76 }
        contentWidth: availableWidth
        clip: true
        ScrollBar.vertical.policy: ScrollBar.AsNeeded

        ColumnLayout {
            // на большом экране колонка не растягивается во всю ширину: строки остаются читаемыми
            width: Math.min(scroll.availableWidth - 32, 760)
            x: Math.max(16, (scroll.availableWidth - width) / 2)
            spacing: 14

            Item { Layout.preferredHeight: 4 }
            Text { text: "Настройки"; font.pixelSize: 28; font.weight: Font.Bold; font.letterSpacing: -0.8; color: Theme.text; Layout.leftMargin: 6 }

            Section {
                heading: "Горячая клавиша"
                ToggleRow {
                    title: "Управлять записью с клавиатуры"
                    hint: "Работает, когда окно свёрнуто или закрыто в трей. Удерживайте комбинацию полсекунды."
                    checked: win.draft.hotkey_enabled === true
                    onToggled: (v) => win.setValue("hotkey_enabled", v)
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    opacity: win.draft.hotkey_enabled ? 1 : 0.45
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 44
                        radius: 14
                        color: Theme.core
                        readonly property bool mine: backend.capturing && backend.captureTarget === "hotkey"
                        border.color: mine ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.7) : Theme.shellLine
                        Row {
                            anchors.verticalCenter: parent.verticalCenter
                            x: 14
                            spacing: 6
                            visible: !parent.mine
                            Repeater { model: win.hotkeyLabel.split(" + "); KeyCap { required property string modelData; text: modelData } }
                        }
                        Text { visible: parent.mine; x: 14; anchors.verticalCenter: parent.verticalCenter; text: "Нажмите комбинацию и отпустите…"; font.pixelSize: 14; color: Theme.accent }
                    }
                    PillButton {
                        readonly property bool mine: backend.capturing && backend.captureTarget === "hotkey"
                        text: mine ? "Отмена" : "Изменить…"
                        tip: mine ? "Оставить прежнюю комбинацию" : "Задать новую комбинацию: нажмите нужные клавиши и отпустите"
                        implicitHeight: 44
                        onClicked: mine ? backend.stopCapture() : backend.startCapture()
                    }
                }
                Text { text: "Сейчас нажато: " + (backend.liveKeys || "ничего"); font.pixelSize: 12; color: Theme.textTertiary }
                Text {
                    visible: win.hotkeyWarning !== ""
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: win.hotkeyWarning
                    font.pixelSize: 13
                    color: Theme.pause
                }
                Text {
                    visible: backend.inputMonitoringMissing
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "macOS не даёт Говорилке видеть клавиши. Включите её в «Системные настройки → Конфиденциальность и безопасность → Мониторинг ввода» и перезапустите."
                    font.pixelSize: 13
                    color: Theme.record
                }
                Label { text: "По комбинации" }
                ComboField {
                    id: actionBox
                    model: ["Открыть круговое меню у курсора", "Сразу начать или остановить запись"]
                    onActivated: win.setValue("hotkey_action", currentIndex === 1 ? "record" : "menu")
                }
            }

            Section {
                id: dictationSection
                heading: "Диктовка"
                ToggleRow {
                    title: "Диктовка в любое поле"
                    hint: "Зажмите комбинацию и говорите. Отпустите — текст появится там, где стоит курсор: в браузере, Claude, Discord, Telegram, Word. Внизу экрана в это время видна плашка с голосом."
                    checked: win.draft.dictation_enabled === true
                    onToggled: (v) => win.setValue("dictation_enabled", v)
                }
                ToggleRow {
                    title: "Wake-word «Вокс»"
                    hint: "В простое Говорилка слушает микрофон и ждёт слово «Вокс»: услышала — спросит команду («останови запись», «подведи итоги»). Распознавание — только на этом компьютере, разговор никуда не уходит. Во время записи и диктовки прослушка выключена."
                    checked: win.draft.vox_wake_enabled === true
                    onToggled: (v) => win.setValue("vox_wake_enabled", v)
                }
                ToggleRow {
                    title: "Команды «Вокс» во время записи"
                    hint: "Скажите в микрофон «Вокс, отметка», «Вокс, запиши задачу: …» или «Вокс, что решили?» — Говорилка поставит ★, запишет задачу в итоги или ответит подсказкой. Слушается только ваш микрофон, не собеседники; служебные фразы в транскрипт не попадают. Всё обрабатывается на этом компьютере."
                    checked: win.draft.voice_commands_enabled === true
                    onToggled: (v) => win.setValue("voice_commands_enabled", v)
                }
                Label { text: "Термины проекта" }
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: 42
                    radius: 14
                    color: Theme.core
                    border.color: glossaryField.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
                    TextField {
                        id: glossaryField
                        anchors.fill: parent
                        leftPadding: 14
                        color: Theme.text
                        placeholderText: "Р7-Офис, TestIT, YouTrack, GigaAM, Кубернетес"
                        placeholderTextColor: Theme.textTertiary
                        font.pixelSize: 13
                        selectByMouse: true
                        background: Item {}
                        text: win.draft.project_glossary || ""
                        onEditingFinished: win.setValue("project_glossary", text)
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    Text {
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: "Говорилка сама исправит услышанные варианты в эти написания («ютрек» → «YouTrack», «горилка» → «Говорилка»), а модель итогов будет писать термины так же. Разделители: запятая, точка с запятой или новая строка; составят глоссарий и быстрым полем на главном окне перед звонком."
                        font.pixelSize: 12
                        lineHeight: 1.2
                        color: Theme.textTertiary
                    }
                    PillButton {
                        text: "Импорт из файла…"
                        iconName: "folder"
                        tip: "Текстовый файл: термины по одному на строку или через запятую"
                        onClicked: glossaryDialog.open()
                    }
                }
                FileDialog {
                    id: glossaryDialog
                    title: "Импорт терминов проекта"
                    fileMode: FileDialog.OpenFile
                    nameFilters: ["Текстовые файлы (*.txt)", "Все файлы (*)"]
                    onAccepted: backend.importGlossary(selectedFile)
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    opacity: win.draft.dictation_enabled ? 1 : 0.45
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 44
                        radius: 14
                        color: Theme.core
                        readonly property bool mine: backend.capturing && backend.captureTarget === "dictation"
                        border.color: mine ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.7) : Theme.shellLine
                        Row {
                            anchors.verticalCenter: parent.verticalCenter
                            x: 14
                            spacing: 6
                            visible: !parent.mine
                            Repeater { model: win.dictationLabel.split(" + "); KeyCap { required property string modelData; text: modelData } }
                        }
                        Text { visible: parent.mine; x: 14; anchors.verticalCenter: parent.verticalCenter; text: "Нажмите комбинацию и отпустите…"; font.pixelSize: 14; color: Theme.accent }
                    }
                    PillButton {
                        readonly property bool mine: backend.capturing && backend.captureTarget === "dictation"
                        text: mine ? "Отмена" : "Изменить…"
                        tip: mine ? "Оставить прежнюю комбинацию" : "Задать комбинацию диктовки: нажмите нужные клавиши и отпустите"
                        implicitHeight: 44
                        onClicked: mine ? backend.stopCapture() : backend.startDictationCapture()
                    }
                }
                Text {
                    visible: win.dictationWarning !== ""
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: win.dictationWarning
                    font.pixelSize: 13
                    color: Theme.pause
                }
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: Qt.platform.os === "osx"
                          ? "Чтобы текст вставлялся сам, macOS нужен «Универсальный доступ» для Говорилки. Без него текст окажется в буфере: нажмите ⌘V."
                          : "Прежнее содержимое буфера обмена вернётся на место сразу после вставки."
                    font.pixelSize: 12
                    color: Theme.textTertiary
                }
            }

            Section {
                heading: "Запись"
                Label { text: "Модель распознавания" }
                // Каталог: сначала видна только выбранная модель, «Все модели» раскрывают остальные.
                ColumnLayout {
                    id: catalogList
                    Layout.fillWidth: true
                    spacing: 8
                    property bool expanded: false
                    readonly property bool customChosen: backend.isCustomModel(win.draft.model || "")
                    Repeater {
                        model: backend.catalog
                        ModelCard {
                            required property var modelData
                            info: modelData
                            selected: win.draft.model === modelData.key
                            visible: catalogList.expanded || selected
                            downloading: backend.modelDownloading === modelData.key
                            fraction: backend.modelDownloadFraction
                            busy: backend.modelDownloading !== ""
                            onChoose: { win.customOpen = false; win.setValue("model", modelData.key) }
                            onDownload: backend.downloadModel(modelData.key)
                            onRemove: backend.deleteModel(modelData.key)
                        }
                    }
                    Rectangle {   // выбрана своя модель
                        visible: catalogList.customChosen
                        Layout.fillWidth: true
                        implicitHeight: 52
                        radius: 14
                        color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, Theme.dark ? 0.12 : 0.08)
                        border.color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.55)
                        Text {
                            anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; leftMargin: 16; rightMargin: 16 }
                            elide: Text.ElideMiddle
                            text: backend.modelLabel(win.draft.model || "")
                            font.pixelSize: 14
                            font.weight: Font.DemiBold
                            color: Theme.text
                        }
                    }
                    RowLayout {
                        spacing: 8
                        PillButton {
                            text: catalogList.expanded ? "Свернуть" : "Все модели (" + backend.catalog.length + ")"
                            iconName: "chevron"
                            tip: "Другие модели: для звонков, других языков, слабых компьютеров"
                            onClicked: catalogList.expanded = !catalogList.expanded
                        }
                        PillButton {
                            text: "Своя модель…"
                            tip: "Модель с Hugging Face или из папки на компьютере"
                            onClicked: win.customOpen = !win.customOpen
                        }
                    }
                    Text {
                        visible: catalogList.expanded
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: "Точность — сколько слов из 100 модель пишет верно на русской речи, скорость — насколько быстро она работает на обычном процессоре (замеры onnx-asr). У моделей с пунктуацией точность чуть ниже из-за того, как её считают, а читать их текст удобнее. Выбранная модель скачается при первой записи, если не скачать её заранее."
                        font.pixelSize: 12
                        lineHeight: 1.2
                        color: Theme.textTertiary
                    }
                }

                StorageRow { kind: "asr" }

                // ----- своя модель: с Hugging Face или из папки на компьютере -----
                ColumnLayout {
                    id: customPanel
                    Layout.fillWidth: true
                    visible: win.customOpen
                    spacing: 8
                    property string kind: "hf"
                    Text {
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: "Говорилка понимает модели в формате ONNX: NeMo (FastConformer, Parakeet, Canary), Vosk/Kaldi, T-One, Whisper и GigaAM. Перед выбором модель проверяется: загружается и прогоняется через неё тишина."
                        font.pixelSize: 12
                        lineHeight: 1.2
                        color: Theme.textTertiary
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 7
                        ChipToggle { exclusive: true; text: "С Hugging Face"; iconName: "open"; checked: customPanel.kind === "hf"; onClicked: customPanel.kind = "hf"; tip: "Скачать модель по адресу вида автор/репозиторий. В репозитории должен быть config.json с model_type" }
                        ChipToggle { exclusive: true; text: "Папка на компьютере"; iconName: "folder"; checked: customPanel.kind === "dir"; onClicked: customPanel.kind = "dir"; tip: "Использовать готовые файлы модели из папки: ничего не копируется и не скачивается" }
                    }
                    FieldBox {
                        id: customField
                        trailingButton: customPanel.kind === "dir"
                        placeholder: customPanel.kind === "hf" ? "автор/репозиторий, например istupakov/gigaam-v3-onnx" : "Папка с файлами модели"
                        onBrowse: { folderDialog.target = customField; folderDialog.open() }
                    }
                    ComboField {
                        id: customType
                        visible: customPanel.kind === "dir"
                        model: backend.customTypes
                        textRole: "label"
                    }
                    Text {
                        visible: customPanel.kind === "dir"
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: "Нужные файлы: " + backend.customTypes[customType.currentIndex].files
                        font.pixelSize: 12
                        color: Theme.textTertiary
                    }
                    ToggleRow {
                        visible: customPanel.kind === "hf"
                        title: "Облегчённая версия (int8)"
                        hint: "Файлы в 3–4 раза меньше. Если в репозитории её нет, проверка скажет об этом"
                        checked: customInt8.value
                        onToggled: (v) => customInt8.value = v
                        QtObject { id: customInt8; property bool value: false }
                    }
                    RowLayout {
                        spacing: 10
                        PillButton {
                            text: win.customChecking ? "Проверяю…" : "Проверить и выбрать"
                            iconName: "check"
                            variant: "primary"
                            enabled: !win.customChecking && customField.text.trim() !== ""
                            tip: "Скачать (если нужно), загрузить модель и проверить, что она работает"
                            onClicked: {
                                win.customChecking = true
                                win.customMessage = ""
                                backend.checkCustomModel(customPanel.kind, customField.text,
                                                         backend.customTypes[customType.currentIndex].id, customInt8.value)
                            }
                        }
                        LoadRing { visible: win.customChecking; fraction: backend.loadFraction; size: 22 }
                        Text {
                            visible: win.customChecking && backend.loading
                            text: backend.loadFraction >= 0 ? Math.round(backend.loadFraction * 100) + "%" : "загружаю…"
                            font.pixelSize: 12
                            color: Theme.textSecondary
                        }
                    }
                    Text {
                        visible: win.customMessage !== ""
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: win.customMessage
                        font.pixelSize: 13
                        lineHeight: 1.2
                        color: win.customOk ? Theme.success : Theme.danger
                    }
                }
                Label { text: "Освобождать память, когда запись не идёт" }
                ComboField {
                    id: unloadBox
                    model: ["Через 5 минут", "Через 10 минут", "Через 30 минут", "Никогда"]
                    onActivated: win.setValue("unload_after_min", [5, 10, 30, 0][currentIndex])
                }
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Модели занимают около гигабайта. Если не записывать, Говорилка выгрузит их и будет занимать около 200 МБ. Следующая запись начнётся на пару секунд позже."
                    font.pixelSize: 12
                    lineHeight: 1.2
                    color: Theme.textTertiary
                }
                ToggleRow {
                    title: "Предзагрузка моделей при запуске"
                    hint: "Выбранная модель распознавания сразу грузится в память после старта — диктовка по горячей клавише начнется без ожидания. Скачанной модели нет — Говорилка ничего не качает при старте: все скачает первая запись, с прогрессом на экране"
                    checked: win.draft.preload_models === true
                    onToggled: (v) => win.setValue("preload_models", v)
                }
                Label { text: "Куда сохранять транскрипты" }
                FieldBox { id: folderField; trailingButton: true; onBrowse: { folderDialog.target = folderField; folderDialog.open() } }
                ToggleRow { title: "Микрофон"; hint: "Ваш голос — «Я»"; checked: win.draft.capture_mic === true; onToggled: (v) => win.setValue("capture_mic", v) }
                ToggleRow { title: "Звук компьютера"; hint: "Собеседники из Zoom, Teams, Телемоста, браузера"; checked: win.draft.capture_system === true; onToggled: (v) => win.setValue("capture_system", v) }
                ToggleRow { title: "Убирать эхо колонок"; hint: "Эхоподавление: без наушников слова собеседника не попадут в ваш микрофон"; checked: win.draft.echo_filter === true; onToggled: (v) => win.setValue("echo_filter", v) }
                ToggleRow { title: "Шумоподавление"; hint: "Убирает фоновый шум — улицу, клавиатуру, кафе — из звука перед распознаванием. Включается и выключается прямо во время записи"; checked: win.draft.noise_suppression === true; onToggled: (v) => win.setValue("noise_suppression", v) }
                ToggleRow { title: "Записывать экран"; hint: "Видео рядом с транскриптом: по репликам видно, что было на экране в этот момент"; checked: win.draft.record_screen === true; onToggled: (v) => win.setValue("record_screen", v) }
                Label { text: "Видео: частота кадров"; visible: win.draft.record_screen === true }
                ComboField {
                    id: recordFpsBox
                    visible: win.draft.record_screen === true
                    model: ["5 — экономно (слайды)", "15 — обычно", "30 — плавно"]
                    onActivated: win.setValue("record_fps", [5, 15, 30][currentIndex])
                }
                Label { text: "Видео: разрешение"; visible: win.draft.record_screen === true }
                ComboField {
                    id: recordResBox
                    visible: win.draft.record_screen === true
                    model: ["Родное разрешение экрана", "Не выше 1080p", "Не выше 720p — слабым компьютерам"]
                    onActivated: win.setValue("record_resolution", ["native", "1080", "720"][currentIndex])
                }
                Label { text: "Видео хранить"; visible: win.draft.record_screen === true }
                ComboField {
                    id: recordKeepBox
                    visible: win.draft.record_screen === true
                    model: ["Всегда — видео не удаляется", "30 дней", "90 дней", "365 дней (год)"]
                    onActivated: win.setValue("record_keep_days", [0, 30, 90, 365][currentIndex])
                }
                Label {
                    visible: win.draft.record_screen === true
                    text: "Видео старше срока Говорилка удаляет сама при запуске и при старте записи. Транскрипты не трогаются."
                    font.pixelSize: 12
                    color: Theme.textTertiary
                }
                RowLayout {   // M1 шаг 4 (AC-1.4): запоминание «всегда главный» сбрасывается здесь же
                    Layout.fillWidth: true
                    visible: win.draft.record_screen_always_main === true
                    spacing: 10
                    Text {
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: "Перед записью экран не спрашиваем: всегда главный"
                        font.pixelSize: 13
                        color: Theme.textSecondary
                    }
                    PillButton { text: "Спрашивать"; tip: "Снова показывать выбор экрана перед каждой записью"; implicitHeight: 36; onClicked: win.setValue("record_screen_always_main", false) }
                }
                ToggleRow { title: "Различать голоса"; hint: "«Собеседник 1», «Собеседник 2»… у каждого свой цвет. После созвона подписи уточняются по всем фразам сразу. Список участников Говорилка читает из окна Zoom или Телемоста сама. Нажмите на имя в ленте, чтобы подписать человека."; checked: win.draft.split_speakers === true; onToggled: (v) => win.setValue("split_speakers", v) }
                ToggleRow { title: "Живой перевод"; hint: "Каждая реплика получает перевод второй строкой в ленте и в файле транскрипта. Движок и направление выбираются ниже; облачный перевод отправляет текст реплик провайдеру."; checked: win.draft.translate_enabled === true; onToggled: (v) => win.setValue("translate_enabled", v) }
                RowLayout {   // LT-2: движок перевода — модель на компьютере или облако по ключу (OQ-P2)
                    visible: win.draft.translate_enabled === true
                    spacing: 8
                    ChipToggle { exclusive: true; text: "На компьютере"; iconName: "power"; checked: win.draft.translate_engine !== "cloud"; onClicked: win.setValue("translate_engine", "local"); tip: "Модель перевода целиком на этом компьютере, без интернета" }
                    ChipToggle { exclusive: true; text: "Облачный (по ключу)"; iconName: "sparkle"; checked: win.draft.translate_engine === "cloud"; onClicked: win.pickCloudEngine(); tip: "Нейросеть провайдера по вашему ключу API: текст реплик уходит ей напрямую" }
                }
                RowLayout {   // LT-2: направление перевода (на EN→RU локальной модели пока нет — подсказка ниже)
                    visible: win.draft.translate_enabled === true
                    spacing: 8
                    ChipToggle { exclusive: true; text: "RU → EN"; checked: win.draft.translate_direction !== "en-ru"; onClicked: win.setValue("translate_direction", "ru-en") }
                    ChipToggle { exclusive: true; text: "EN → RU"; checked: win.draft.translate_direction === "en-ru"; onClicked: win.setValue("translate_direction", "en-ru") }
                }
                Text {   // LT-2: облачному движку нужен ключ — тот же, что у подсказок (FR-T7 рядом с выбором)
                    visible: win.draft.translate_enabled === true && win.draft.translate_engine === "cloud"
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Нужен ключ API — тот же, что для подсказок: раздел «Подсказки в звонке» ниже. Текст ваших реплик будет отправляться провайдеру."
                    font.pixelSize: 13
                    color: Theme.textSecondary
                }
                Text {   // LT-2: локальный EN→RU — модели ещё нет, говорим сразу, а не после записи
                    visible: win.draft.translate_enabled === true && win.draft.translate_engine !== "cloud" && win.draft.translate_direction === "en-ru"
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Локальной модели EN→RU пока нет: для этого направления выберите облачный движок выше."
                    font.pixelSize: 13
                    color: Theme.textSecondary
                }
                Rectangle {   // LT-1 шаг 4: локальная модель перевода скачивается из каталога (LT-2: только для локального RU→EN)
                    Layout.fillWidth: true
                    visible: win.draft.translate_enabled === true && win.draft.translate_engine !== "cloud" && win.draft.translate_direction !== "en-ru"
                    implicitHeight: 72
                    radius: 12
                    color: Theme.coreRaised
                    border.color: Theme.shellLine
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 14
                        anchors.rightMargin: 14
                        spacing: 10
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 2
                            Text { text: "Модель перевода (русский → английский)"; font.pixelSize: 13; font.weight: Font.DemiBold; color: Theme.text }
                            Text {
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                                text: backend.translationModel.state === "ready" ? "Скачана: перевод работает полностью офлайн"
                                    : backend.translationModel.state === "downloading" ? "Скачивается… " + Math.round(backend.translationModel.progress * 100) + "%"
                                    : "Ещё не скачана: без неё перевод в записи не появится"
                                font.pixelSize: 12
                                color: Theme.textSecondary
                            }
                        }
                        PillButton {
                            visible: backend.translationModel.state === "missing"
                            text: "Скачать"
                            implicitHeight: 36
                            onClicked: backend.downloadTranslationModel()
                        }
                        Text {
                            visible: backend.translationModel.state === "ready"
                            text: "Готово"
                            font.pixelSize: 13
                            color: Theme.success
                        }
                    }
                }
                ToggleRow {
                    title: "Запоминать голоса знакомых"
                    hint: "Подписав человека именем, вы больше не будете делать это снова: Говорилка узнает его в следующих созвонах. Хранится только числовой отпечаток голоса (не запись), локально на этом компьютере, никуда не отправляется."
                    checked: win.draft.remember_voices === true
                    onToggled: (v) => win.setValue("remember_voices", v)
                }
                RowLayout {
                    Layout.fillWidth: true
                    visible: backend.knownVoices > 0
                    Text { text: "В памяти голосов: " + backend.knownVoices; font.pixelSize: 13; color: Theme.textSecondary; Layout.fillWidth: true }
                    PillButton { text: "Забыть всех"; tip: "Стереть все запомненные голоса с этого компьютера"; variant: "danger"; implicitHeight: 36; onClicked: backend.forgetVoices() }
                }
                Label { text: "Участники созвона" }
                FieldBox { id: participantsField; placeholder: "Например: Аня Орлова, Петя Ким. Реплики подписываются их именами с самого начала" }
                Text {
                    text: "Не вписываете — Говорилка прочитает список участников из окна созвона сама."
                    font.pixelSize: 12
                    color: Theme.textSecondary
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                }
            }

            Section {
                heading: "Запуск и вид"
                ToggleRow { title: "Запускать при входе в систему"; hint: "Говорилка стартует свёрнутой в трей и ждёт горячую клавишу"; checked: win.autostart; onToggled: (v) => win.autostart = v }
                ToggleRow { title: "Плашка «● Запись» поверх окон"; hint: "Видно, что запись идёт, даже когда окно скрыто. Её видите только вы: в демонстрации экрана её нет"; checked: win.draft.show_indicator === true; onToggled: (v) => win.setValue("show_indicator", v) }
                ToggleRow { title: "Меньше движения"; hint: "Вместо подъёма и пружин — короткое растворение"; checked: win.draft.reduce_motion === true; onToggled: (v) => win.setValue("reduce_motion", v) }
                Label { text: "Тема" }
                ComboField {
                    id: themeBox
                    model: ["Как в системе", "Тёмная", "Светлая"]
                    onActivated: win.setValue("theme", ["system", "dark", "light"][currentIndex])
                }
                Label { text: "Напоминание о записи" }
                Row {
                    spacing: 8
                    Rectangle {
                        implicitWidth: 110
                        implicitHeight: 38
                        radius: 12
                        color: Theme.core
                        border.color: reminderTime.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6)
                                                               : Theme.shellLine
                        TextField {
                            id: reminderTime
                            objectName: "reminderTime"
                            anchors.fill: parent
                            leftPadding: 12
                            color: Theme.text
                            placeholderText: "10:00"
                            placeholderTextColor: Theme.textTertiary
                            font.pixelSize: 13
                            selectByMouse: true
                            background: Item {}
                            onEditingFinished: win.setReminderTime(text)
                        }
                    }
                    Row {
                        spacing: 6
                        Repeater {
                            model: [["1", "пн"], ["2", "вт"], ["3", "ср"], ["4", "чт"], ["5", "пт"], ["6", "сб"], ["7", "вс"]]
                            delegate: ChipToggle {
                                id: dayChip
                                text: modelData[1]
                                onClicked: win.toggleReminderDay(modelData[0])
                                Binding {
                                    target: dayChip
                                    property: "checked"
                                    value: (win.draft.reminder_days || "").indexOf(modelData[0]) >= 0
                                }
                            }
                        }
                    }
                }
                Text {
                    text: "В выбранные дни в указанное время Говорилка напомнит о записи уведомлением в трей. "
                          + "Пустое время — напоминание выключено."
                    font.pixelSize: 12
                    color: Theme.textTertiary
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    lineHeight: 1.2
                }
            }

            Section {
                visible: backend.accessAvailable
                heading: "Разрешения macOS"
                AccessRows { Layout.fillWidth: true }
            }

            Section {
                id: assistantSection
                heading: "Подсказки в звонке"
                readonly property var preset: backend.apiPresets[apiBox.currentIndex] || backend.apiPresets[0]
                readonly property bool api: win.draft.assistant_source === "api"
                ToggleRow {
                    title: "Подсказывать ответы на вопросы собеседника"
                    hint: "Во время записи нейросеть слышит вопросы собеседника и сразу предлагает ответ в отдельном окне поверх всех. Включить и выключить можно и кнопкой «Подсказки» в шапке главного окна."
                    checked: win.draft.assistant_enabled === true
                    onToggled: (v) => win.setValue("assistant_enabled", v)
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    opacity: win.draft.assistant_enabled ? 1 : 0.5
                    Label { text: "Кто отвечает" }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 7
                        ChipToggle { exclusive: true; text: "Модель на компьютере"; iconName: "power"; checked: !assistantSection.api; onClicked: win.setValue("assistant_source", "local"); tip: "Разговор не покидает компьютер. Нужна память и время на ответ" }
                        ChipToggle { exclusive: true; text: "Через нейросеть в интернете"; iconName: "sparkle"; checked: assistantSection.api; onClicked: win.setValue("assistant_source", "api"); tip: "OpenAI, DeepSeek, OpenRouter, Claude или свой адрес по вашему ключу: быстрее и умнее" }
                    }
                    Label { text: "Озвучка ответа голосом" }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 7
                        ChipToggle { exclusive: true; text: "Без голоса"; checked: win.draft.assistant_voice !== true; onClicked: win.setValue("assistant_voice", false); tip: "Ответ только текстом" }
                        ChipToggle { exclusive: true; text: "Дмитрий"; iconName: "speaker"; checked: win.draft.assistant_voice === true && win.draft.assistant_voice_id !== "irina"; onClicked: (win.setValue("assistant_voice", true), win.setValue("assistant_voice_id", "dmitri")); tip: "Мужской голос: ответ читается вслух" }
                        ChipToggle { exclusive: true; text: "Ирина"; iconName: "speaker"; checked: win.draft.assistant_voice === true && win.draft.assistant_voice_id === "irina"; onClicked: (win.setValue("assistant_voice", true), win.setValue("assistant_voice_id", "irina")); tip: "Женский голос: ответ читается вслух" }
                    }
                    Text {
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: "Ответ читает локальная нейросеть Piper: речь синтезируется на этом компьютере, текст никуда не уходит. Голосовая модель (около 63 МБ) скачается при первом ответе. Piper распространяется под GPL-3.0 — см. THIRD_PARTY_NOTICES.md."
                        font.pixelSize: 12
                        lineHeight: 1.2
                        color: Theme.textTertiary
                    }
                    Text {
                        visible: !assistantSection.api
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: "Отвечает " + backend.summaryModel.title + " — та же модель, что пишет итоги (выбирается в разделе «Итоги»). Она работает вместе с распознаванием, поэтому памяти нужно примерно на 1,5 ГБ больше. Ответ — через 3–10 секунд, на слабом компьютере дольше."
                        font.pixelSize: 12
                        lineHeight: 1.2
                        color: Theme.textTertiary
                    }
                    ColumnLayout {
                        visible: assistantSection.api
                        Layout.fillWidth: true
                        spacing: 8
                        ComboField {
                            id: apiBox
                            model: backend.apiPresets
                            textRole: "label"
                            onActivated: win.setValue("assistant_api_preset", backend.apiPresets[currentIndex].id)
                        }
                        Text { Layout.fillWidth: true; wrapMode: Text.WordWrap; text: assistantSection.preset.hint; font.pixelSize: 12; color: Theme.textTertiary }
                        FieldBox { id: apiUrlField; visible: assistantSection.preset.id === "custom"; placeholder: "https://адрес-сервиса/v1" }
                        FieldBox { id: apiModelField; placeholder: "Модель: " + (assistantSection.preset.model || "название модели") + " (пусто — по умолчанию)" }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            Rectangle {
                                Layout.fillWidth: true
                                implicitHeight: 42
                                radius: 14
                                color: Theme.core
                                border.color: apiKeyField.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
                                TextField {
                                    id: apiKeyField
                                    anchors.fill: parent
                                    leftPadding: 14
                                    echoMode: backend.liveFlags.indexOf("nopassword") >= 0 ? TextInput.Normal : TextInput.Password
                                    color: Theme.text
                                    placeholderText: backend.assistantKeySaved ? "Ключ сохранён. Введите новый, чтобы заменить" : "Ключ API"
                                    placeholderTextColor: Theme.textTertiary
                                    font.pixelSize: 14
                                    background: Item {}
                                }
                            }
                            PillButton {
                                text: "Сохранить ключ"
                                enabled: apiKeyField.text.trim() !== ""
                                tip: "Ключ хранится в «Диспетчере учётных данных» Windows или «Связке ключей» Mac, не в файле настроек"
                                onClicked: { backend.setAssistantKey(apiKeyField.text); apiKeyField.text = "" }
                            }
                        }
                        RowLayout {
                            spacing: 8
                            PillButton {
                                text: "Проверить подключение"
                                enabled: backend.assistantKeySaved
                                tip: "Сохраните настройки, потом проверьте: короткий запрос к провайдеру"
                                onClicked: backend.checkAssistantApi()
                            }
                            PillButton { visible: backend.assistantKeySaved; text: "Удалить ключ"; onClicked: backend.setAssistantKey("") }
                        }
                        Text {
                            Layout.fillWidth: true
                            wrapMode: Text.WordWrap
                            text: "Вопрос собеседника и последние реплики разговора уходят провайдеру. Сам звук и файл транскрипта не уходят."
                            font.pixelSize: 12
                            color: Theme.pause
                        }
                    }
                    Label { text: "Что нейросети знать о вас и теме" }
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: Math.max(100, profileField.implicitHeight + 8)
                        radius: 14
                        color: Theme.core
                        border.color: profileField.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
                        TextArea {   // без своей прокрутки: иначе тачпад застревал в поле, и окно не листалось
                            id: profileField
                            anchors.fill: parent
                            anchors.margins: 4
                            wrapMode: TextEdit.Wrap
                            font.pixelSize: 13
                            color: Theme.text
                            selectByMouse: true
                            placeholderText: "Например: тимлид тестирования в банке, 6 лет опыта"
                            placeholderTextColor: Theme.textTertiary
                            leftPadding: 10; rightPadding: 10; topPadding: 8
                            background: Item {}
                        }
                    }
                    ToggleRow {
                        title: "Отвечать сразу на вопросы"
                        hint: "Выключите, чтобы подсказка появлялась только по кнопке «Ответить» в окне подсказок"
                        checked: win.draft.assistant_auto === true
                        onToggled: (v) => win.setValue("assistant_auto", v)
                    }
                    ToggleRow {
                        title: "Не показывать окно при демонстрации экрана"
                        hint: Qt.platform.os === "osx"
                              ? "На мониторе окно видно вам, а в трансляции его нет. Начиная с macOS 15 часть программ для звонков всё же может его показать: проверьте на своей, начав демонстрацию."
                              : "На мониторе окно видно вам, а в Zoom, Teams, Телемосте и записи экрана его нет (Windows 10 версии 2004 и новее). Фото экрана телефоном это не остановит."
                        checked: win.draft.assistant_hide === true
                        onToggled: (v) => win.setValue("assistant_hide", v)
                    }
                }
            }

            Section {
                id: summarySection
                heading: "Итоги"
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Кто пишет итоги созвона на вкладке «Итоги»: модель на этом компьютере (без интернета, скачивается один раз) "
                          + "или нейросеть по вашему ключу API. "
                          + (backend.ramGb > 0 ? "Памяти у компьютера: " + backend.ramGb + " ГБ." : "")
                    font.pixelSize: 12
                    lineHeight: 1.2
                    color: Theme.textTertiary
                }
                ToggleRow {
                    title: "Считать нейросетью по ключу API"
                    hint: "Быстрее и точнее, особенно на компьютерах с 8 ГБ памяти. Разговор уходит провайдеру — как при отправке в нейросеть. Ключ API и провайдер — в разделе «Подсказки в звонке»."
                    checked: win.draft.summary_cloud === true
                    onToggled: (v) => win.setValue("summary_cloud", v)
                }
                Label { text: "Шаблон итогов" }
                ComboField {
                    id: summaryTemplate
                    model: ["Продуктовая / рабочая", "Ежедневный дейлик", "1-на-1 / Собеседование", "Клиентский звонок", "Встреча команды", "Закрытие сделки"]
                    currentIndex: Math.max(0, ["", "standup", "one_on_one", "client", "team", "deal"].indexOf(win.draft.summary_template))
                    onActivated: win.setValue("summary_template", ["", "standup", "one_on_one", "client", "team", "deal"][currentIndex])
                }
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Шаблон подсказывает модели, какой разбор вести: продуктовая встреча (кратко, решения, задачи, открытые вопросы), дейлик (сделано / планы / блокеры по участникам), 1-на-1 (ключевые темы, договорённости, сильные стороны, зоны роста, следующие шаги), клиентский звонок (задача клиента, возражения, следующие шаги), встречу команды (что обсудили, решения, задачи) или закрытие сделки (условия и цена, возражения, следующие шаги). Тот же выбор есть перед сборкой итогов на вкладке «Итоги»."
                    font.pixelSize: 12
                    lineHeight: 1.2
                    color: Theme.textTertiary
                }
                Repeater {
                    model: backend.llmCatalog
                    ModelCard {
                        required property var modelData
                        info: modelData
                        // «пусто» в настройках — модель по памяти компьютера: её и показываем выбранной
                        selected: win.draft.summary_model === modelData.key
                                  || (win.draft.summary_model === "" && backend.summaryModel.key === modelData.key)
                        downloading: backend.llmDownloading === modelData.key
                        fraction: backend.llmDownloadFraction
                        busy: backend.llmDownloading !== ""
                        onChoose: win.setValue("summary_model", modelData.key)
                        cancellable: true
                        onDownload: backend.downloadLlm(modelData.key)
                        onCancel: backend.cancelLlmDownload()
                        onRemove: backend.deleteLlm(modelData.key)
                    }
                }
                Label { text: "Своя модель итогов (.gguf)" }
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: 42
                    radius: 14
                    color: Theme.core
                    border.color: customLlmField.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
                    TextField {
                        id: customLlmField
                        anchors.fill: parent
                        leftPadding: 14
                        color: Theme.text
                        placeholderText: "Путь к файлу .gguf, например C:\\Models\\qwen3-ft-Q4_K_M.gguf"
                        placeholderTextColor: Theme.textTertiary
                        font.pixelSize: 13
                        selectByMouse: true
                        background: Item {}
                        text: win.draft.summary_model_path || ""
                        onEditingFinished: win.setValue("summary_model_path", text.trim())
                    }
                }
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Свою модель можно дообучить на своём архиве созвонов (tools/FINETUNE.md). Если путь указан, итоги считает она — важнее выбора карточкой выше; пустое поле — обычная модель из каталога."
                    font.pixelSize: 12
                    lineHeight: 1.2
                    color: Theme.textTertiary
                }
                StorageRow { kind: "llm" }
            }

            Section {
                id: glossarySection
                heading: "Личный словарь"
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Слова, которые Говорилка пишет правильно: имена, названия, термины. Пара «как слышится → как правильно» работает в диктовке, расшифровке и подсказках. Свои пары Говорилка запоминает и сама — когда вы правите слово дважды."
                    font.pixelSize: 12
                    lineHeight: 1.2
                    color: Theme.textTertiary
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Rectangle {
                        Layout.preferredWidth: 190
                        implicitHeight: 38
                        radius: 12
                        color: Theme.core
                        border.color: newVariant.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
                        TextField {
                            id: newVariant
                            anchors.fill: parent
                            leftPadding: 12
                            color: Theme.text
                            placeholderText: "Как слышится"
                            placeholderTextColor: Theme.textTertiary
                            font.pixelSize: 13
                            selectByMouse: true
                            background: Item {}
                            onAccepted: glossaryAdd.clicked()
                        }
                    }
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 38
                        radius: 12
                        color: Theme.core
                        border.color: newCanonical.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
                        TextField {
                            id: newCanonical
                            anchors.fill: parent
                            leftPadding: 12
                            color: Theme.text
                            placeholderText: "Как правильно: например, Kubernetes"
                            placeholderTextColor: Theme.textTertiary
                            font.pixelSize: 13
                            selectByMouse: true
                            background: Item {}
                            onAccepted: glossaryAdd.clicked()
                        }
                    }
                    PillButton {
                        id: glossaryAdd
                        text: "Добавить"
                        enabled: newVariant.text.trim() !== "" && newCanonical.text.trim() !== ""
                        onClicked: {
                            backend.addGlossaryPair(newVariant.text.trim(), newCanonical.text.trim())
                            newVariant.text = ""
                            newCanonical.text = ""
                            glossaryList.reload()
                        }
                    }
                }
                ColumnLayout {
                    id: glossaryList
                    property var pairs: []
                    function reload() { pairs = backend.glossaryPairs() || [] }
                    Layout.fillWidth: true
                    spacing: 6
                    Repeater {
                        model: glossaryList.pairs
                        delegate: RowLayout {
                            required property var modelData
                            Layout.fillWidth: true
                            spacing: 8
                            Text {
                                Layout.fillWidth: true
                                elide: Text.ElideRight
                                text: modelData.variant + "  →  " + modelData.canonical
                                font.pixelSize: 13
                                color: Theme.text
                            }
                            PillButton {
                                text: "Убрать"
                                implicitHeight: 28
                                tip: "Убрать пару из словаря"
                                onClicked: { backend.removeGlossaryPair(modelData.variant); glossaryList.reload() }
                            }
                        }
                    }
                }
                Text {
                    visible: glossaryList.pairs.length === 0
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Пока пусто. Добавьте пару вручную или научите Говорилку: поправьте слово в тексте, и она запомнит замену."
                    font.pixelSize: 12
                    lineHeight: 1.2
                    color: Theme.textTertiary
                }
            }

            Section {
                id: updatesSection
                heading: "Обновления"
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 12
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        Text {
                            Layout.fillWidth: true
                            wrapMode: Text.WordWrap
                            text: "Говорилка " + (backend.appVersion === "dev" ? (backend.isTrialBuild ? "— пробная сборка" : "из исходников") : backend.appVersion)
                            font.pixelSize: Theme.fontBody
                            font.weight: Font.DemiBold
                            color: Theme.text
                        }
                        Text {
                            visible: backend.appVersion === "dev" && backend.isTrialBuild
                            Layout.fillWidth: true
                            wrapMode: Text.WordWrap
                            text: "Обновления для неё отключены: новую версию ставьте с GitHub вручную"
                            font.pixelSize: 12
                            color: Theme.textSecondary
                        }
                        Text {
                            Layout.fillWidth: true
                            wrapMode: Text.WordWrap
                            visible: text !== ""
                            text: backend.updateStatus === "available"
                                  ? "Доступна версия " + backend.updateInfo.version + (backend.canInstallUpdate ? ". Нажмите «Установить»: Говорилка сама обновится и перезапустится." : ". Скачайте файл, закройте Говорилку и запустите его.")
                                  : backend.updateMessage
                            font.pixelSize: 12
                            color: backend.updateStatus === "error" ? Theme.danger : backend.updateStatus === "latest" ? Theme.success : Theme.textSecondary
                        }
                    }
                    PillButton {
                        text: backend.updateStatus === "checking" ? "Проверяю…" : "Проверить обновление"
                        iconName: "bolt"
                        enabled: backend.updateStatus !== "checking"
                        tip: "Спросить у GitHub, вышла ли новая версия"
                        onClicked: backend.checkForUpdates()
                    }
                }
                Text {
                    visible: backend.installHint !== "" && backend.updateStatus === "available"
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: backend.installHint
                    font.pixelSize: 12
                    color: Theme.pause
                }
                Text {
                    visible: backend.installError !== ""
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: backend.installError
                    font.pixelSize: 12
                    color: Theme.danger
                }
                RowLayout {
                    visible: backend.updateStatus === "available"
                    spacing: 8
                    PillButton {
                        text: backend.installing ? "Устанавливаю…" : backend.canInstallUpdate ? "Установить" : "Скачать"
                        variant: "primary"
                        iconName: "save"
                        enabled: !backend.installing
                        tip: backend.canInstallUpdate ? "Скачать, проверить и установить новую версию; Говорилка перезапустится сама" : "Скачать новую версию"
                        onClicked: backend.installUpdate()
                    }
                    PillButton { text: "Описание на GitHub"; tip: "Что изменилось в новой версии: страница релиза на GitHub"; onClicked: backend.openReleasePage() }
                    PillButton { text: "Пропустить эту версию"; tip: "Больше не напоминать об этой версии"; onClicked: backend.skipUpdate() }
                }
                ToggleRow {
                    title: "Проверять обновления сами"
                    hint: "Раз в сутки Говорилка анонимно спрашивает у github.com, не вышла ли новая версия. Ничего о вас не отправляется, кроме обычного адреса компьютера"
                    checked: win.draft.check_updates === true
                    onToggled: (v) => win.setValue("check_updates", v)
                }
                PillButton {
                    text: "Сообщить о проблеме"
                    iconName: "edit"
                    tip: "Открыть форму на GitHub: версия и журнал подставятся сами, вы дописываете, что случилось"
                    onClicked: backend.reportProblem()
                }
                Text {
                    text: "В сообщение попадёт журнал: версия, система, последние записи. Текста разговоров в нём "
                          + "нет, но есть пути и имя пользователя — просмотрите перед отправкой."
                    font.pixelSize: 12
                    color: Theme.textTertiary
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    lineHeight: 1.2
                }
            }

            Section {
                heading: "Нейросеть"
                Label { text: "Куда отправлять разговор" }
                ComboField {
                    id: aiBox
                    model: backend.aiChoices
                    textRole: "label"
                    onActivated: win.setValue("ai_target", backend.aiChoices[currentIndex].id)
                    function find(id) { for (let i = 0; i < backend.aiChoices.length; ++i) if (backend.aiChoices[i].id === id) return i; return 0 }
                }
                Label { visible: win.hasDesktopApp; text: "Где открывать ChatGPT, Claude и Claude Code" }
                ComboField {
                    id: openBox
                    visible: win.hasDesktopApp
                    model: backend.aiOpenChoices
                    textRole: "label"
                    onActivated: win.setValue("ai_open_in", backend.aiOpenChoices[currentIndex].id)
                }
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Говорилка открывает чат и сама вставляет в него разговор, даже если вы ещё не вошли в аккаунт: вставка случится после входа. Проверьте текст и нажмите Enter. Claude Code читает файл сам."
                    font.pixelSize: 12
                    lineHeight: 1.2
                    color: Theme.textTertiary
                }
                Label { visible: win.claudeCode; text: "Где запускать Claude Code (пусто — в папке транскриптов)" }
                FieldBox { id: claudeField; visible: win.claudeCode; trailingButton: true; onBrowse: { folderDialog.target = claudeField; folderDialog.open() } }
                Label { text: "Что попросить ({file} — транскрипт)" }
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: Math.max(128, promptField.implicitHeight + 8)
                    radius: 14
                    color: Theme.core
                    border.color: promptField.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
                    TextArea {   // без своей прокрутки: иначе тачпад застревал в поле, и окно не листалось
                        id: promptField
                        anchors.fill: parent
                        anchors.margins: 4
                        wrapMode: TextEdit.Wrap
                        font.pixelSize: 13
                        color: Theme.text
                        selectByMouse: true
                        leftPadding: 10; rightPadding: 10; topPadding: 8
                        background: Item {}
                    }
                }
            }
            Item { Layout.preferredHeight: 20 }
        }
    }

    // нижняя панель с кнопками, стеклом поверх прокрутки
    Rectangle {
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: 76
        color: Theme.glass
        Rectangle { anchors { left: parent.left; right: parent.right; top: parent.top } height: 1; color: Theme.hairline }
        RowLayout {
            anchors { fill: parent; leftMargin: 24; rightMargin: 24 }
            spacing: 10
            PillButton { text: "Как пользоваться"; tip: "Все возможности Говорилки: что умеет и что появилось нового"; iconName: "bolt"; onClicked: { win.close(); backend.showFeatures("all") } }
            Item { Layout.fillWidth: true }
            PillButton { text: "Отмена"; tip: "Закрыть без изменений (Esc)"; onClicked: win.close() }
            PillButton {
                variant: "primary"
                text: "Сохранить"
                tip: "Применить все настройки сразу"
                iconName: "check"
                onClicked: {
                    win.draft.transcripts_dir = folderField.text
                    win.draft.participants = participantsField.text
                    var reminderSlotTime = win.normalizedTime(reminderTime.text)
                    // клик по «Сохранить» не уводит фокус из поля: onEditingFinished не успевает вернуть
                    // прежнее время, поэтому мусор здесь сохраняем как прежнее значение, а не сбрасываем
                    win.draft.reminder_time = reminderSlotTime === null
                        ? (reminderTime.text.trim() === "" ? "" : (win.draft.reminder_time || ""))
                        : reminderSlotTime
                    win.draft.claude_workdir = claudeField.text
                    win.draft.claude_prompt = promptField.text
                    win.draft.assistant_profile = profileField.text
                    win.draft.assistant_api_url = apiUrlField.text
                    win.draft.assistant_api_model = apiModelField.text
                    // только изменённое: тумблеры главного окна и знакомство могли поменять настройки,
                    // пока это окно было открыто, и старая копия не должна их откатить
                    const changed = {}
                    for (const key in win.draft)
                        if (JSON.stringify(win.draft[key]) !== JSON.stringify(win.original[key])) changed[key] = win.draft[key]
                    backend.applySettings(changed, win.autostart)
                    win.close()
                }
            }
        }
    }
    // Esc в открытом списке закрывает только список, а не всё окно
    Shortcut {
        sequences: ["Escape"]
        enabled: !actionBox.popup.visible && !apiBox.popup.visible && !themeBox.popup.visible && !aiBox.popup.visible && !unloadBox.popup.visible && !customType.popup.visible && !recordFpsBox.popup.visible && !recordResBox.popup.visible && !recordKeepBox.popup.visible
        onActivated: win.close()
    }
}
