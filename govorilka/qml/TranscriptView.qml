import QtQuick
import QtQuick.Controls
import QtMultimedia  // M2 шаг 2: плеер видео рядом с транскриптом

// Лента транскрипта. Реплики одного говорящего идут группой: кружок с инициалом и имя только у первой.
// Новые строки появляются коротким подъёмом с растворением; если вы прокрутили вверх, лента не дёргается,
// а снизу появляется кнопка «к последней фразе».
// Текст выделяется мышью сплошь через несколько реплик, как в обычном документе: Ctrl+C (⌘C) копирует выделенное,
// Ctrl+A (⌘A) выделяет всё, правая кнопка открывает меню. Само копирование делает Backend (copyRequested).
Item {
    id: root
    property var model
    // Бэкенд может отсутствовать (мини-окна тестов): видео-свойства тогда просто выключены, а не ошибка загрузки
    readonly property var backendRef: typeof backend !== "undefined" ? backend : null
    property string hotkeyLabel: ""
    property bool recording: false
    signal renameRequested(string voiceId, string name, color tint)
            signal editMarkRequested(int row, string text)
    signal editSpeechRequested(int row, string text)
    signal copyRequested(int startRow, int startPos, int endRow, int endPos)
    signal copyAllRequested()

    // ---------- выделение: от (aRow, aPos) — где нажали, до (bRow, bPos) — куда дотянули ----------
    readonly property int endOfRow: 1000000   // «до конца строки», если строка сейчас не создана (за краем ленты)
    property int aRow: -1
    property int aPos: 0
    property int bRow: -1
    property int bPos: 0
    readonly property bool hasSelection: aRow >= 0 && bRow >= 0 && (aRow !== bRow || aPos !== bPos)
    readonly property color selectionTint: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.35)

    function ordered() {
        return aRow < bRow || (aRow === bRow && aPos <= bPos) ? [aRow, aPos, bRow, bPos] : [bRow, bPos, aRow, aPos]
    }
    function rangeFor(row, length) {   // какой кусок строки row выделен: [начало, конец]
        if (!hasSelection) return [0, 0]
        const o = ordered()
        if (row < o[0] || row > o[2]) return [0, 0]
        return [row === o[0] ? Math.min(o[1], length) : 0, row === o[2] ? Math.min(o[3], length) : length]
    }
    function rowSelected(row) {
        if (!hasSelection) return false
        const o = ordered()
        return row >= o[0] && row <= o[2]
    }
    function clearSelection() { aRow = -1; bRow = -1 }
    function selectAll() {
        if (list.count === 0) return
        aRow = 0; aPos = 0; bRow = list.count - 1; bPos = endOfRow
    }
    function openMenu(x, y) { contextMenu.popup(selector, x, y) }
    function copySelection() {
        if (!hasSelection) return
        const o = ordered()
        root.copyRequested(o[0], o[1], o[2], o[3])
    }
    // Точка (x, y) в координатах ленты: какая строка и какой символ под ней.
    function hit(x, y) {
        if (list.count === 0) return null
        const cy = Math.max(0, Math.min(y, list.height - 1))
        let index = list.indexAt(x, cy + list.contentY)
        for (let step = 1; index < 0 && step <= 8; step++)   // промежутки между строками
            index = list.indexAt(x, cy + list.contentY + (y < list.height / 2 ? step : -step) * 2)
        if (index < 0)
            return y >= list.height / 2 ? { row: list.count - 1, pos: endOfRow, header: false } : { row: 0, pos: 0, header: false }
        const loader = list.itemAtIndex(index)
        const row = loader ? loader.item : null
        if (!row || !row.body) {   // отметка или пауза: строка выделяется целиком, а по самой отметке можно щёлкнуть
            const onChip = !!(row && row.chip && row.chip.contains(row.chip.mapFromItem(list, x, y)))
            return { row: index, pos: x > list.width / 2 ? endOfRow : 0, header: false, mark: onChip, text: onChip ? row.markText : "" }
        }
        const inBody = row.body.mapFromItem(list, x, y)
        if (inBody.y < 0) {
            const onName = row.header.visible && row.header.contains(row.header.mapFromItem(list, x, y))
            const onEdit = !!(row.editButton && row.editButton.visible
                              && row.editButton.contains(row.editButton.mapFromItem(list, x, y)))
            return { row: index, pos: 0, header: onName, edit: onEdit }
        }
        if (inBody.y > row.body.height) return { row: index, pos: row.body.length, header: false }
        return { row: index, pos: row.body.positionAt(inBody.x, inBody.y), header: false }
    }

    Shortcut { sequences: [StandardKey.Copy]; enabled: root.hasSelection; onActivated: root.copySelection() }
    Shortcut { sequences: [StandardKey.SelectAll]; enabled: list.count > 0 && root.activeFocus; onActivated: root.selectAll() }
    Keys.onEscapePressed: root.clearSelection()
    Connections {   // лента начата заново (новая запись, другой файл): старое выделение не к чему привязать
        target: root.model
        ignoreUnknownSignals: true
        function onModelReset() { root.clearSelection(); suggestPopup.visible = false }   // подсказка про старое слово иначе применится не туда
    }

    function initials(name) {
        if (name === "Я") return "Я"
        const parts = name.split(" ")
        const digits = parts.length > 1 ? parts[parts.length - 1] : ""
        return parts[0].charAt(0) + (digits.length <= 2 ? digits : "")
    }

    // ---------- видео созвона (M2 шаг 2, FR-14): панель видна только когда у транскрипта есть mp4 ----------
    function videoTime(ms) {
        const s = Math.max(0, Math.floor((ms || 0) / 1000))
        const m = Math.floor(s / 60)
        return m + ":" + (s % 60 < 10 ? "0" : "") + (s % 60)
    }

    MediaPlayer {
        id: player
        objectName: "videoPlayer"
        source: root.backendRef ? root.backendRef.videoSource : ""
        videoOutput: videoOut
        audioOutput: audioOut
        onPositionChanged: if (root.backendRef) root.backendRef.setVideoPosition(position)
    }
    AudioOutput { id: audioOut }

    Rectangle {
        id: videoPanel
        objectName: "videoPanel"
        visible: root.backendRef ? root.backendRef.videoAvailable : false
        anchors { top: parent.top; left: parent.left; right: parent.right }
        anchors.leftMargin: 6; anchors.rightMargin: 6; anchors.topMargin: 6
        height: visible ? videoColumn.implicitHeight + 8 : 0
        radius: 12
        color: Theme.coreRaised
        border.color: Theme.shellLine
        clip: true

        Column {
            id: videoColumn
            anchors { left: parent.left; right: parent.right; top: parent.top }
            anchors.margins: 4
            spacing: 4

            VideoOutput {
                id: videoOut
                width: parent.width
                height: Math.min(width * 9 / 16, 300)
                fillMode: VideoOutput.PreserveAspectFit
            }
            Row {
                id: videoControls
                width: parent.width
                height: 34
                spacing: 8
                PillButton {
                    id: playButton
                    text: player.playbackState === MediaPlayer.PlayingState ? "Пауза" : "Смотреть"
                    iconName: player.playbackState === MediaPlayer.PlayingState ? "pause" : "play"
                    implicitHeight: 34
                    onClicked: player.playbackState === MediaPlayer.PlayingState ? player.pause() : player.play()
                }
                Slider {
                    id: seekBar
                    objectName: "videoSeek"
                    width: Math.max(60, parent.width - playButton.implicitWidth - timeLabel.implicitWidth - 36)
                    y: 3
                    from: 0
                    to: Math.max(1, player.duration)
                    value: player.position
                    onMoved: player.position = Math.round(value)
                }
                Text {
                    id: timeLabel
                    y: 9
                    text: root.videoTime(player.position) + " / " + root.videoTime(player.duration)
                    font.pixelSize: 12
                    color: Theme.textSecondary
                }
            }
        }
    }

    Connections {
        target: root.backendRef
        function onVideoSeekRequested(ms) { player.position = ms; player.play() }  // клик по реплике (AC-14.1)
        function onVideoChanged() { if (!root.backendRef.videoAvailable) player.stop() }
        function onCurrentVideoRowChanged() {  // лента следует за видео (AC-14.2)
            if (player.playbackState === MediaPlayer.PlayingState && root.backendRef.currentVideoRow >= 0)
                list.positionViewAtIndex(root.backendRef.currentVideoRow, ListView.Contain)
        }
    }

    ListView {
        id: list
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom; top: videoPanel.bottom }
        anchors.leftMargin: 6; anchors.rightMargin: 6; anchors.bottomMargin: 6; anchors.topMargin: 2
        clip: true
        model: root.model
        spacing: 2
        boundsBehavior: Flickable.StopAtBounds
        topMargin: 14
        bottomMargin: 20
        property bool follow: true
        onMovementEnded: follow = atYEnd
        onCountChanged: if (follow) Qt.callLater(positionViewAtEnd)

        ScrollBar.vertical: ScrollBar {
            id: feedBar
            policy: ScrollBar.AsNeeded
            // полоса — только когда есть что прокручивать: на пустой ленте серой полосы во всю высоту нет
            visible: list.contentHeight > list.height
            contentItem: Rectangle { implicitWidth: 4; radius: 2; color: Theme.textTertiary; opacity: feedBar.active ? 0.6 : 0.3 }
        }

        delegate: Loader {
            width: ListView.view.width
            required property int index
            required property string kind
            required property string time
            required property string speaker
            required property string text
            required property int colorIndex
            required property bool first
            required property string voiceId
            required property var marks   // сомнительные слова реплики: [{"start", "end", "score", "reason"}]
            required property var entities   // волна 3 (Q4): сущности реплики: [{"start", "end", "kind"}]
            required property real start  // M2 шаг 3: секунда начала строки — момент превью кадра
            required property string translation        // LT-1 шаг 5: живой перевод реплики, пусто — нет
            required property string translationState   // "", pending, ready, failed
            required property string translationLang    // LT-2 шаг 3: "ru" — подпись RU:, иначе EN:
            sourceComponent: kind === "mark" ? markRow : kind === "note" ? noteRow : speechRow
            // растворение только у живых строк: при загрузке длинного файла строки не мигают разом
            readonly property bool animate: !Theme.reduceMotion && ListView.view !== null && ListView.view.count < 40
            opacity: animate ? 0 : 1
            Component.onCompleted: if (animate) appear.start()
            NumberAnimation on opacity { id: appear; running: false; to: 1; duration: Theme.base; easing.type: Easing.BezierSpline; easing.bezierCurve: Theme.easeOut }
        }
    }

    MouseArea {
        id: selector
        anchors.fill: list
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        preventStealing: true
        property real lastX: 0
        property real lastY: 0
        property var pendingMark: null
        function extend(x, y) {
            lastX = x; lastY = y
            const p = root.hit(x, y)
            if (p) { root.bRow = p.row; root.bPos = p.pos }
        }
        onPressed: (mouse) => {
            const p = root.hit(mouse.x, mouse.y)
            if (mouse.button === Qt.RightButton) {
                if (p && !root.rowSelected(p.row)) root.clearSelection()
                root.forceActiveFocus()
                root.openMenu(mouse.x, mouse.y)
                return
            }
            if (p && (p.header || p.edit)) { mouse.accepted = false; return }   // имя или карандаш: это кнопки, не выделение
            if (p && p.mark) { pendingMark = { row: p.row, text: p.text, x: mouse.x, y: mouse.y }; root.forceActiveFocus(); return }   // отметка — как кнопка
            root.forceActiveFocus()   // забираем фокус у полей ввода, чтобы Ctrl+C достался ленте
            if (!p) { root.clearSelection(); return }
            if ((mouse.modifiers & Qt.ShiftModifier) && root.aRow >= 0) { extend(mouse.x, mouse.y); return }
            root.aRow = p.row; root.aPos = p.pos; root.bRow = p.row; root.bPos = p.pos
            lastX = mouse.x; lastY = mouse.y
        }
        onPositionChanged: (mouse) => { if (pressedButtons & Qt.LeftButton && !pendingMark) extend(mouse.x, mouse.y) }
        onReleased: (mouse) => {
            const mark = pendingMark
            pendingMark = null
            if (mark && Math.abs(mouse.x - mark.x) < 6 && Math.abs(mouse.y - mark.y) < 6) {
                root.editMarkRequested(mark.row, mark.text)   // щёлкнули, а не потянули
                return
            }
            if (root.hasSelection) { suggestPopup.visible = false; return }
            // простой щелчок по слову: сомнительное — показываем замены из словаря
            const p = root.hit(mouse.x, mouse.y)
            if (!p || p.header || p.edit || p.mark) { suggestPopup.visible = false; return }
            if (root.backendRef && root.backendRef.videoAvailable) { root.backendRef.seekToRow(p.row); suggestPopup.visible = false; return }  // M2 шаг 2 (AC-14.1): клик ведёт видео на реплику
            const info = backend.wordInfo(p.row, p.pos)
            const loader = list.itemAtIndex(p.row)
            const body = loader && loader.item ? loader.item.body : null
            if (info && (info.reason || (info.suggestions && info.suggestions.length)) && body) {
                suggestPopup.show(p.row, info, body.text, selector.mapToItem(root, mouse.x, mouse.y))
            } else {
                suggestPopup.visible = false
            }
        }
        onDoubleClicked: (mouse) => {   // двойной щелчок — слово
            const p = root.hit(mouse.x, mouse.y)
            if (!p || p.header || p.edit) return
            const loader = list.itemAtIndex(p.row)
            const body = loader && loader.item ? loader.item.body : null
            if (!body) { root.aRow = p.row; root.aPos = 0; root.bRow = p.row; root.bPos = root.endOfRow; return }
            body.cursorPosition = Math.min(p.pos, body.length)
            body.selectWord()
            root.aRow = p.row; root.aPos = body.selectionStart; root.bRow = p.row; root.bPos = body.selectionEnd
        }
        onWheel: (wheel) => wheel.accepted = false   // колесо прокручивает ленту как обычно
        // Дотянули до края: лента прокручивается сама, выделение растёт.
        Timer {
            interval: 30
            repeat: true
            running: selector.pressed && (selector.pressedButtons & Qt.LeftButton) && (selector.lastY < 24 || selector.lastY > selector.height - 24)
            onTriggered: {
                const speed = selector.lastY < 24 ? -Math.min(40, 24 - selector.lastY + 6) : Math.min(40, selector.lastY - selector.height + 30)
                const top = list.originY - list.topMargin
                const bottom = Math.max(top, list.originY + list.contentHeight + list.bottomMargin - list.height)
                list.follow = false
                list.contentY = Math.max(top, Math.min(list.contentY + speed, bottom))
                selector.extend(selector.lastX, selector.lastY)
            }
        }
    }

    component MenuRow: MenuItem {
        id: menuRow
        property string keys: ""
        implicitHeight: 34
        contentItem: Item {
            Text { anchors.left: parent.left; anchors.leftMargin: 4; anchors.verticalCenter: parent.verticalCenter; text: menuRow.text; font.pixelSize: 13; color: menuRow.enabled ? Theme.text : Theme.textTertiary }
            Text { anchors.right: parent.right; anchors.rightMargin: 4; anchors.verticalCenter: parent.verticalCenter; text: menuRow.keys; font.pixelSize: 12; color: Theme.textTertiary }
        }
        background: Rectangle { radius: 7; color: menuRow.highlighted && menuRow.enabled ? Theme.hover : "transparent" }
    }
    readonly property string mod: Qt.platform.os === "osx" ? "⌘" : "Ctrl+"
    Menu {
        id: contextMenu
        padding: 6
        background: Rectangle { implicitWidth: 270; radius: 12; color: Theme.coreRaised; border.color: Theme.shellLine }
        MenuRow { text: "Копировать"; keys: root.mod + "C"; enabled: root.hasSelection; onTriggered: root.copySelection() }
        MenuRow { text: "Выделить всё"; keys: root.mod + "A"; enabled: list.count > 0; onTriggered: root.selectAll() }
        MenuSeparator { contentItem: Rectangle { implicitHeight: 1; color: Theme.hairline } }
        MenuRow { text: "Скопировать весь разговор"; enabled: list.count > 0; onTriggered: root.copyAllRequested() }
    }

    // ---------- замены для сомнительного слова ----------

    property int suggestRow: -1
    property var suggestInfo: ({})
    property string suggestText: ""

    Rectangle {
        id: suggestPopup
        visible: false
        z: 300
        radius: 12
        color: Theme.coreRaised
        border.color: Theme.shellLine
        width: 264
        height: popupCol.implicitHeight + 18

        function show(row, info, text, at) {
            root.suggestRow = row
            root.suggestInfo = info
            root.suggestText = text
            x = Math.max(8, Math.min(at.x + 10, root.width - width - 8))
            y = Math.max(8, Math.min(at.y + 14, root.height - height - 8))
            visible = true
        }

        Column {
            id: popupCol
            x: 14; y: 9
            width: 236
            spacing: 2
            Text {
                text: "«" + (root.suggestInfo.word || "") + "»"
                font.pixelSize: 13
                font.weight: Font.DemiBold
                color: Theme.text
                elide: Text.ElideRight
                width: 236
            }
            Text {
                visible: root.suggestInfo.reason !== ""
                width: 236
                text: root.suggestInfo.reason === "модель" ? "Модель сомневалась в этом слове" : "Слова нет в словаре русского языка"
                font.pixelSize: 11
                color: Theme.textTertiary
                wrapMode: Text.WordWrap
            }
            Repeater {
                model: root.suggestInfo.suggestions || []
                delegate: AbstractButton {
                    required property var modelData
                    width: 236
                    height: 30
                    contentItem: Text {
                        text: modelData
                        font.pixelSize: 14
                        color: Theme.accent
                        leftPadding: 6
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideRight
                    }
                    background: Rectangle { radius: 7; color: parent.hovered ? Theme.hover : "transparent" }
                    onClicked: {
                        backend.fixWord(root.suggestRow, root.suggestInfo.start, root.suggestInfo.end, modelData)
                        suggestPopup.visible = false
                    }
                }
            }
            AbstractButton {
                width: 236
                height: 30
                contentItem: Text {
                    text: "Поправить вручную…"
                    font.pixelSize: 13
                    color: Theme.textSecondary
                    leftPadding: 6
                    verticalAlignment: Text.AlignVCenter
                }
                background: Rectangle { radius: 7; color: parent.hovered ? Theme.hover : "transparent" }
                onClicked: {
                    suggestPopup.visible = false
                    root.editSpeechRequested(root.suggestRow, root.suggestText)
                }
            }
        }
    }

    // ---------- строки ----------

    Component {
        id: speechRow
        Item {
            id: speech
            objectName: "speechRow"  // M2 шаг 2: строка находится по имени (подсветка видео, превью)
            readonly property bool partial: parent.kind === "partial"
            readonly property bool videoCurrent: root.backendRef ? root.backendRef.videoAvailable && !partial && root.backendRef.currentVideoRow === parent.index : false  // M2 шаг 2 (AC-14.2)
            readonly property bool thumbReady: thumb.status === Image.Ready  // M2 шаг 3: высота строки только за загруженным кадром
            readonly property color tint: Theme.speakerColor(parent.colorIndex)
            readonly property bool showHeader: parent.first
            readonly property bool canRename: parent.colorIndex >= 0 && !partial   // «Я» и недосказанное не переименовываем
            property alias body: body
            property alias header: header
            property alias editButton: editBtn
            width: parent.width
            implicitHeight: body.implicitHeight + (showHeader ? header.height + 18 : 6)
                + (translationText.visible ? translationText.implicitHeight + 6
                   : translatingText.visible || translationFailed.visible ? 22 : 0)
                + (speech.thumbReady ? thumb.height + 8 : 0)  // M2 шаг 3: превью кадра под репликой, перевод не перекрывает

            Rectangle {   // подсветка строки под позицией видео (M2 шаг 2, AC-14.2): под содержимым, чтобы не мешать наведению
                z: -1
                anchors.fill: parent
                anchors.margins: 2
                radius: 10
                visible: speech.videoCurrent
                color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.14)
                border.color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.35)
            }

            HoverHandler { id: rowHover }   // правка реплики: карандаш появляется при наведении
            IconButton {
                id: editBtn
                visible: rowHover.hovered && !speech.partial && !root.hasSelection
                x: speech.width - 30
                y: 12
                iconName: "edit"
                tip: "Поправить реплику: текст сохранится в ленте и в файле"
                onClicked: root.editSpeechRequested(speech.parent.index, speech.parent.text)
            }

            Rectangle {   // кружок с инициалом
                visible: speech.showHeader
                x: 18; y: 14
                width: 30; height: 30; radius: 15
                color: Qt.rgba(speech.tint.r, speech.tint.g, speech.tint.b, Theme.dark ? 0.16 : 0.13)
                border.color: Qt.rgba(speech.tint.r, speech.tint.g, speech.tint.b, 0.35)
                Text {
                    anchors.centerIn: parent
                    text: root.initials(speech.parent.speaker)
                    font.pixelSize: 12
                    font.weight: Font.Bold
                    color: speech.tint
                }
            }
            Row {
                id: header
                visible: speech.showHeader
                x: 60; y: 14
                height: visible ? 18 : 0
                spacing: 9
                AbstractButton {
                    id: nameButton
                    enabled: speech.canRename
                    hoverEnabled: true
                    focusPolicy: speech.canRename ? Qt.TabFocus : Qt.NoFocus
                    implicitHeight: 24   // цель нажатия не меньше 24 px
                    implicitWidth: Math.min(nameText.implicitWidth + 8, 280)
                    Accessible.name: speech.canRename ? "Подписать «" + speech.parent.speaker + "» именем" : speech.parent.speaker
                    onClicked: root.renameRequested(speech.parent.voiceId, speech.parent.speaker, speech.tint)
                    background: Rectangle {
                        radius: 6
                        color: nameButton.visualFocus ? Qt.rgba(speech.tint.r, speech.tint.g, speech.tint.b, 0.16) : "transparent"
                    }
                    contentItem: Text {
                        id: nameText
                        width: nameButton.width
                        elide: Text.ElideRight
                        text: speech.parent.speaker
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                        color: speech.tint
                        font.underline: nameButton.hovered && speech.canRename
                        verticalAlignment: Text.AlignVCenter
                        horizontalAlignment: Text.AlignHCenter
                    }
                    HoverHandler { cursorShape: speech.canRename ? Qt.PointingHandCursor : Qt.ArrowCursor }
                    Tip { text: "Подписать именем: оно встанет во все реплики этого человека"; shown: nameButton.hovered && speech.canRename }
                }
                Text {
                    text: speech.parent.time
                    font.pixelSize: Theme.fontMeta
                    font.features: { "tnum": 1 }
                    color: Theme.textTertiary
                    anchors.baseline: parent.children[0].baseline
                }
            }
            TextEdit {
                id: body
                x: 60
                y: speech.showHeader ? header.y + header.height + 4 : 2
                width: Math.min(speech.width - x - 26, 900)   // на широком экране строки не тянутся на полтора метра
                text: speech.parent.text + (speech.partial ? " " : "")
                readOnly: true
                selectByMouse: false        // мышью выделяет вся лента сразу (selector ниже), а не каждая реплика отдельно
                activeFocusOnPress: false
                persistentSelection: true
                wrapMode: TextEdit.Wrap
                font.pixelSize: Theme.fontBody
                font.italic: speech.partial
                color: speech.partial ? Theme.textTertiary : Theme.text
                selectionColor: root.selectionTint
                selectedTextColor: Theme.text
                readonly property var range: root.rangeFor(speech.parent.index, length)
                function applyRange() { if (range[1] > range[0]) select(range[0], range[1]); else deselect() }
                onRangeChanged: Qt.callLater(applyRange)   // не внутри привязки: select() меняет поле, и Qt видел бы петлю
                Component.onCompleted: applyRange()
                HoverHandler { cursorShape: Qt.IBeamCursor }
                Repeater {   // волна 3 (Q4): мягкая подложка сущностей — сумм, дат, чисел и имён
                    model: speech.partial ? [] : (speech.parent.entities || [])
                    delegate: Rectangle {
                        required property var modelData
                        readonly property var startRect: body.positionToRectangle(modelData.start)
                        readonly property var endRect: body.positionToRectangle(modelData.end)
                        visible: endRect.y === startRect.y   // сущность не должна переноситься между строками
                        x: startRect.x - 1
                        y: startRect.y + 1
                        width: Math.max(10, endRect.x - startRect.x + 2)
                        height: Math.max(8, startRect.height - 1)
                        radius: 3
                        color: modelData.kind === "money" ? "#2E7D32" : modelData.kind === "date" ? "#1565C0"
                             : modelData.kind === "name" ? "#6A1B9A" : "#EF6C00"
                        opacity: 0.16
                    }
                }
                Repeater {   // подчёркивание сомнительных слов: где модель сомневалась или слова нет в словаре
                    model: speech.partial ? [] : (speech.parent.marks || [])
                    delegate: Rectangle {
                        required property var modelData
                        readonly property var startRect: body.positionToRectangle(modelData.start)
                        readonly property var endRect: body.positionToRectangle(modelData.end)
                        visible: endRect.y === startRect.y   // слово не должно переноситься между строками
                        x: startRect.x   // дочерний элемент body: смещения на body.x/y уже не нужны
                        y: startRect.y + startRect.height - 3
                        width: Math.max(8, endRect.x - startRect.x)
                        height: 2
                        radius: 1
                        color: modelData.reason === "модель" ? "#E8A33D" : "#E06666"
                        opacity: 0.9
                    }
                }
                Rectangle {   // курсор недосказанной фразы
                    visible: speech.partial
                    width: 2; height: 15; radius: 1
                    color: Theme.accent
                    x: body.positionToRectangle(body.length).x + 3
                    y: body.positionToRectangle(body.length).y + 2
                    SequentialAnimation on opacity {
                        running: speech.partial && !Theme.reduceMotion
                        loops: Animation.Infinite
                        NumberAnimation { to: 0.15; duration: 520 }
                        NumberAnimation { to: 1; duration: 520 }
                    }
                }
            }
            // LT-1 шаг 5: живой перевод второй строкой под репликой
            Text {
                id: translationText
                readonly property string state: speech.parent.translationState || ""
                visible: state === "ready" && (speech.parent.translation || "") !== ""
                x: 60
                y: body.y + body.implicitHeight + 4
                width: body.width
                text: (speech.parent.translationLang === "ru" ? "RU: " : "EN: ") + (speech.parent.translation || "")  // LT-2: подпись по языку перевода
                wrapMode: Text.Wrap
                font.pixelSize: Theme.fontBody - 1
                font.italic: true
                color: Theme.textSecondary
                Accessible.name: "Перевод: " + text
            }
            Text {
                id: translatingText
                visible: translationText.state === "pending"
                x: 60
                y: body.y + body.implicitHeight + 4
                text: "перевожу…"
                font.pixelSize: Theme.fontMeta
                color: Theme.textTertiary
            }
            Row {
                id: translationFailed
                visible: translationText.state === "failed"
                x: 60
                y: body.y + body.implicitHeight + 4
                spacing: 10
                Text {
                    text: "Перевод не удался"
                    font.pixelSize: Theme.fontMeta
                    color: Theme.danger
                }
                Text {
                    text: "повторить"
                    font.pixelSize: Theme.fontMeta
                    font.underline: true
                    color: Theme.accent
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: backend.retryTranslation(speech.parent.index)
                    }
                }
            }
            // M2 шаг 3 (FR-15): превью кадра экрана на момент реплики; без видео — ничего (пустой источник)
            Rectangle {
                x: 60
                y: body.y + body.implicitHeight + (translationText.visible ? translationText.implicitHeight + 4 : translatingText.visible || translationFailed.visible ? 22 : 0) + 8
                width: 182; height: speech.thumbReady ? 104 : 0  // невидимая обёртка не даёт картинке грузиться — высоту держит это поле
                radius: 8
                color: Theme.coreRaised
                border.color: Theme.shellLine
                Image {
                    id: thumb
                    objectName: "thumb"
                    anchors.fill: parent
                    anchors.margins: 2
                    fillMode: Image.PreserveAspectCrop
                    asynchronous: true
                    source: (!speech.partial && root.backendRef && root.backendRef.videoAvailable && speech.parent.start >= 0)
                            ? "image://thumbs/" + (speech.parent.start + root.backendRef.videoOffset).toFixed(2) : ""
                }
            }
        }
    }

    Component {
        id: markRow
        Item {
            id: markItem
            readonly property Item row: parent
            property alias chip: chipBox
            readonly property string markText: row.text
            width: parent.width
            implicitHeight: 44
            Rectangle { anchors.fill: parent; anchors.leftMargin: 50; anchors.rightMargin: 20; radius: 8; color: root.selectionTint; visible: root.rowSelected(markItem.row.index) }
            Accessible.role: Accessible.StaticText
            Accessible.name: "Отметка " + row.time + ": " + row.text
            Rectangle {
                id: chipBox
                objectName: "markChip"
                x: 58; anchors.verticalCenter: parent.verticalCenter
                height: 30
                width: Math.min(markContent.implicitWidth + 30, markItem.width - 80)
                radius: 15
                color: chipHover.hovered ? Qt.rgba(Theme.mark.r, Theme.mark.g, Theme.mark.b, 0.2) : Theme.markSoft
                border.color: Qt.rgba(Theme.mark.r, Theme.mark.g, Theme.mark.b, chipHover.hovered ? 0.6 : 0.35)
                HoverHandler { id: chipHover; cursorShape: Qt.PointingHandCursor }
                Tip { text: "Нажмите, чтобы подписать отметку своими словами"; shown: chipHover.hovered }
                Row {
                    id: markContent
                    anchors.centerIn: parent
                    spacing: 8
                    Icon { name: "star"; size: 15; color: Theme.mark; anchors.verticalCenter: parent.verticalCenter }
                    Text { id: markLabel; text: markItem.row.text; width: Math.min(implicitWidth, markItem.width - 200); elide: Text.ElideRight; font.pixelSize: 13; font.weight: Font.DemiBold; color: Theme.mark; anchors.verticalCenter: parent.verticalCenter }
                    Text { text: markItem.row.time; font.pixelSize: Theme.fontMeta; color: Theme.textTertiary; anchors.verticalCenter: parent.verticalCenter }
                    Icon { visible: chipHover.hovered; name: "edit"; size: 13; color: Theme.mark; anchors.verticalCenter: parent.verticalCenter }
                }
            }
        }
    }

    Component {
        id: noteRow
        Item {
            id: noteItem
            readonly property Item row: parent
            width: parent.width
            implicitHeight: 40
            Rectangle { anchors.fill: parent; anchors.leftMargin: 50; anchors.rightMargin: 20; radius: 8; color: root.selectionTint; visible: root.rowSelected(noteItem.row.index) }
            Rectangle { anchors.verticalCenter: parent.verticalCenter; x: 60; width: (parent.width - noteText.implicitWidth) / 2 - 76; height: 1; color: Theme.hairline }
            Text {
                id: noteText
                anchors.centerIn: parent
                width: Math.min(implicitWidth, parent.width - 200)
                elide: Text.ElideRight
                text: noteItem.row.text + " · " + noteItem.row.time
                font.pixelSize: Theme.fontMeta
                font.letterSpacing: 0.4
                color: Theme.textTertiary
            }
            Rectangle { anchors.verticalCenter: parent.verticalCenter; anchors.right: parent.right; anchors.rightMargin: 26; width: (parent.width - noteText.implicitWidth) / 2 - 40; height: 1; color: Theme.hairline }
        }
    }

    // ---------- пусто ----------

    Column {
        anchors.centerIn: parent
        spacing: 14
        visible: list.count === 0
        opacity: visible ? 1 : 0
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 76; height: 76; radius: 38
            gradient: Gradient {
                GradientStop { position: 0; color: Qt.rgba(Theme.accentA.r, Theme.accentA.g, Theme.accentA.b, 0.22) }
                GradientStop { position: 1; color: Qt.rgba(Theme.accentB.r, Theme.accentB.g, Theme.accentB.b, 0.10) }
            }
            border.color: Qt.rgba(Theme.accentA.r, Theme.accentA.g, Theme.accentA.b, 0.3)
            Icon { anchors.centerIn: parent; name: root.recording ? "wave" : "mic"; size: 30; color: Theme.accent }
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: root.recording ? "Слушаю…" : "Здесь появится разговор"
            font.pixelSize: 18
            font.weight: Font.DemiBold
            font.letterSpacing: -0.2
            color: Theme.text
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 330
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            text: root.recording ? "Как только кто-то заговорит, текст побежит здесь — ваш голос и голоса собеседников отдельно."
                                 : "Нажмите запись или откройте аудио и видео. Можно и не открывать окно: зажмите горячую клавишу."
            font.pixelSize: 13
            lineHeight: 1.3
            color: Theme.textSecondary
        }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 6
            visible: !root.recording && root.hotkeyLabel !== ""
            Repeater {
                model: root.hotkeyLabel.split(" + ")
                KeyCap { required property string modelData; text: modelData }
            }
        }
    }

    // ---------- к последней фразе ----------

    AbstractButton {
        id: jump
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 16
        implicitHeight: 36
        implicitWidth: jumpRow.implicitWidth + 32
        focusPolicy: Qt.TabFocus
        hoverEnabled: true
        visible: opacity > 0
        opacity: !list.follow && list.count > 0 ? 1 : 0
        Accessible.name: "К последней фразе"
        Tip { text: "Прокрутить вниз и снова следить за новыми фразами"; shown: jump.hovered }
        Behavior on opacity { NumberAnimation { duration: Theme.base } }
        onClicked: { list.follow = true; list.positionViewAtEnd() }
        background: Rectangle {
            radius: 18
            color: jump.down ? Theme.pressed : Theme.glass
            border.color: jump.visualFocus ? Theme.accent : Theme.shellLine
            border.width: jump.visualFocus ? 2 : 1
        }
        contentItem: Item {   // подпись и стрелка ровно по центру пилюли
            Row {
                id: jumpRow
                anchors.centerIn: parent
                spacing: 6
                Text { text: "К последней фразе"; font.pixelSize: 13; font.weight: Font.Medium; color: Theme.text; anchors.verticalCenter: parent.verticalCenter }
                Icon { name: "chevron"; size: 14; color: Theme.textSecondary; rotation: 90; anchors.verticalCenter: parent.verticalCenter }
            }
        }
    }
}
