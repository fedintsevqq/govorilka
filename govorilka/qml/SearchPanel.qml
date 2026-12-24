import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Вкладка «Поиск»: умный поиск по прошлым созвонам. Запрос можно надиктовать голосом:
// зажмите комбинацию диктовки и скажите — текст вставится в поле поиска, как в любое поле.
Item {
    id: root
    property string query: ""
    property bool searched: false
    property int periodDays: 0   // 0 — всё время, иначе за последние дни
    property string kind: ""   // волна 3 (Q4): "" — любой сорт, иначе decision/deadline/money

    // поиск идёт в фоне (backend.runSearch): чтение архива не вешает окно; результаты — backend.searchResults
    function runSearch() {
        root.searched = true
        backend.runSearch(field.text.trim(), speakerField.text.trim(), root.periodDays, root.kind)
    }

    function reset() {
        root.query = ""
        backend.clearSearchResults()
        backend.clearMemory()
        root.searched = false
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 18
        spacing: 10

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 44
                radius: Theme.radiusControl
                color: Theme.core
                border.color: field.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
                TextField {
                    id: field
                    anchors.fill: parent
                    leftPadding: 14
                    color: Theme.text
                    placeholderText: "Слово, имя или тема; фразу — в кавычках"
                    placeholderTextColor: Theme.textTertiary
                    font.pixelSize: 14
                    selectByMouse: true
                    background: Item {}
                    Accessible.name: "Поиск по прошлым созвонам"
                    onTextChanged: {
                        root.query = text
                        if (text.trim() === "") {
                            root.reset()
                            debounce.stop()
                        } else {
                            debounce.restart()
                        }
                    }
                    onAccepted: root.runSearch()
                }
            }
            IconButton { iconName: "search"; tip: "Искать"; onClicked: root.runSearch() }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Text {
                text: "Кто сказал:"
                font.pixelSize: Theme.fontMeta
                color: Theme.textTertiary
            }
            Rectangle {
                Layout.preferredWidth: 160
                implicitHeight: 32
                radius: Theme.radiusControl
                color: Theme.core
                border.color: speakerField.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
                TextField {
                    id: speakerField
                    anchors.fill: parent
                    leftPadding: 12
                    color: Theme.text
                    placeholderText: "любой"
                    placeholderTextColor: Theme.textTertiary
                    font.pixelSize: 13
                    selectByMouse: true
                    background: Item {}
                    Accessible.name: "Фильтр по участнику"
                    onTextChanged: if (root.query.trim() !== "") debounce.restart()
                    onAccepted: root.runSearch()
                }
            }
            Item { width: 4 }
            ChipToggle { exclusive: true; text: "Всё время"; checked: root.periodDays === 0; onClicked: (root.periodDays = 0, root.query.trim() !== "" ? root.runSearch() : undefined) }
            ChipToggle { exclusive: true; text: "Сегодня"; checked: root.periodDays === 1; onClicked: (root.periodDays = 1, root.query.trim() !== "" ? root.runSearch() : undefined) }
            ChipToggle { exclusive: true; text: "Неделя"; checked: root.periodDays === 7; onClicked: (root.periodDays = 7, root.query.trim() !== "" ? root.runSearch() : undefined) }
            ChipToggle { exclusive: true; text: "Месяц"; checked: root.periodDays === 31; onClicked: (root.periodDays = 31, root.query.trim() !== "" ? root.runSearch() : undefined) }
            Item { Layout.fillWidth: true }
        }

        RowLayout {   // волна 3 (Q4): только реплики одного смыслового сорта
            Layout.fillWidth: true
            spacing: 8
            Text {
                text: "Сорт:"
                font.pixelSize: Theme.fontMeta
                color: Theme.textTertiary
            }
            ChipToggle { exclusive: true; text: "Всё"; checked: root.kind === ""; onClicked: (root.kind = "", root.query.trim() !== "" ? root.runSearch() : undefined) }
            ChipToggle { exclusive: true; text: "Решения"; checked: root.kind === "decision"; onClicked: (root.kind = "decision", root.query.trim() !== "" ? root.runSearch() : undefined) }
            ChipToggle { exclusive: true; text: "Сроки"; checked: root.kind === "deadline"; onClicked: (root.kind = "deadline", root.query.trim() !== "" ? root.runSearch() : undefined) }
            ChipToggle { exclusive: true; text: "Суммы"; checked: root.kind === "money"; onClicked: (root.kind = "money", root.query.trim() !== "" ? root.runSearch() : undefined) }
            Item { Layout.fillWidth: true }
        }

        RowLayout {   // волна 4 (Q4): вопрос памяти — ответ модели со ссылками на реплики
            Layout.fillWidth: true
            spacing: 10
            PillButton {
                text: "Спросить память"
                iconName: "sparkle"
                implicitHeight: 36
                enabled: root.query.trim() !== "" && !backend.memoryAsking
                tip: "Ответит модель по выдержкам из прошлых созвонов и укажет источники"
                onClicked: backend.askMemory(field.text.trim())
            }
            Text {
                visible: backend.memoryAsking
                text: "Спрашиваю память…"
                font.pixelSize: Theme.fontMeta
                color: Theme.textTertiary
            }
            Item { Layout.fillWidth: true }
        }

        Rectangle {   // карточка ответа памяти: текст модели и реплики-источники (клик открывает файл)
            visible: (backend.memoryAnswer.answer || "") !== ""
            Layout.fillWidth: true
            implicitHeight: memCol.implicitHeight + 20
            radius: Theme.radiusCore
            color: Theme.core
            border.color: Theme.accent

            ColumnLayout {
                id: memCol
                anchors.fill: parent
                anchors.margins: 10
                anchors.leftMargin: 14
                anchors.rightMargin: 14
                spacing: 6

                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: backend.memoryAnswer.answer || ""
                    font.pixelSize: Theme.fontBody
                    color: Theme.text
                }
                Repeater {
                    model: backend.memoryAnswer.sources || []
                    delegate: Text {
                        required property var modelData
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: (modelData.when ? modelData.when + " · " : "") + (modelData.stamp || "") + "  " +
                              (modelData.speaker ? modelData.speaker + ": " : "") + modelData.text
                        font.pixelSize: Theme.fontMeta
                        color: Theme.accent
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: backend.openCallFile(parent.modelData.file)
                        }
                    }
                }
            }
        }

        Text {
            Layout.fillWidth: true
            text: "Можно надиктовать: зажмите комбинацию диктовки и скажите — текст вставится в поле."
            font.pixelSize: Theme.fontMeta
            color: Theme.textTertiary
        }

        Text {
            visible: root.query.trim() === ""
            Layout.fillWidth: true
            Layout.topMargin: 30
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            text: "Ищет по всем сохранённым расшифровкам: слова в любом падеже, имена и темы.\nНужный созвон откроется одним нажатием."
            font.pixelSize: Theme.fontBody
            color: Theme.textTertiary
        }

        Text {
            visible: backend.searching
            Layout.fillWidth: true
            Layout.topMargin: 30
            horizontalAlignment: Text.AlignHCenter
            text: "Ищу по архиву…"
            font.pixelSize: Theme.fontBody
            color: Theme.textTertiary
        }

        Text {
            visible: root.searched && root.query.trim() !== "" && !backend.searching && backend.searchResults.length === 0
            Layout.fillWidth: true
            Layout.topMargin: 30
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            text: "Ничего не нашли. Попробуйте другое слово или его начало."
            font.pixelSize: Theme.fontBody
            color: Theme.textTertiary
        }

        ListView {
            id: list
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 8
            model: backend.searchResults
            ScrollBar.vertical: ScrollBar {}

            delegate: Rectangle {
                id: card
                required property var modelData
                width: list.width
                height: content.implicitHeight + 20
                radius: Theme.radiusCore
                color: cardMouse.containsMouse ? Theme.hover : Theme.core
                border.color: Theme.shellLine

                ColumnLayout {
                    id: content
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: 10
                    anchors.leftMargin: 14
                    anchors.rightMargin: 14
                    spacing: 4

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        Text {
                            text: card.modelData.title + (card.modelData.when ? " · " + card.modelData.when : "")
                            elide: Text.ElideRight
                            Layout.fillWidth: true
                            font.pixelSize: Theme.fontMeta
                            color: Theme.textSecondary
                        }
                        Text {
                            text: card.modelData.stamp
                            font.pixelSize: Theme.fontMeta
                            font.features: { "tnum": 1 }
                            color: Theme.textTertiary
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        text: (card.modelData.speaker ? card.modelData.speaker + ": " : "") + card.modelData.text
                        font.pixelSize: Theme.fontBody
                        color: Theme.text
                    }
                    Text {   // волна 3 (Q4): смысловые сорта находки
                        Layout.fillWidth: true
                        visible: (card.modelData.tags || []).length > 0
                        text: (card.modelData.tags || []).map(function (t) {
                            return t === "decision" ? "решение" : t === "deadline" ? "срок" : "сумма"
                        }).join(" · ")
                        font.pixelSize: Theme.fontMeta
                        color: Theme.accent
                    }
                    Text {   // LT-1 шаг 6: перевод реплики — по нему тоже находим, показываем второй строкой
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                        visible: (card.modelData.translation || "") !== ""
                        text: "EN: " + (card.modelData.translation || "")
                        font.pixelSize: Theme.fontBody - 1
                        font.italic: true
                        color: Theme.textSecondary
                    }
                }

                MouseArea {
                    id: cardMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: backend.openCallFile(card.modelData.file)
                }
            }
        }
    }

    Timer {
        id: debounce
        interval: 400  // пауза между буквами: ищем, когда запрос набран
        onTriggered: root.runSearch()
    }
}
