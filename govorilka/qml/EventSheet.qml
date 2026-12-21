import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Окно встречи: название, дата, время, место, заметки. Пустое окно — новая встреча, со встречей — правка.
Popup {
    id: sheet
    property var ev: null   // какая встреча открыта (null — новая)
    // чужая встреча по ссылке: её ведёт владелец, здесь только просмотр —
    // правки всё равно откатились бы при следующем обновлении календаря
    readonly property bool foreign: ev !== null && String(ev.source || "").indexOf("ics:") === 0

    // day — день, на который смотрели в календаре: от него считаются даты по умолчанию
    function ask(event, day) {
        ev = event
        errorLabel.text = ""
        if (event) {
            var start = new Date(event.start)
            titleField.text = event.title
            dateField.text = panelFmtDate(start)
            startField.text = panelFmtTime(start)
            endField.text = panelFmtTime(new Date(event.end))
            placeField.text = event.location
            notesField.text = event.notes
        } else {
            var now = new Date()
            var base = day ? new Date(day.getFullYear(), day.getMonth(), day.getDate()) : now
            var isToday = base.toDateString() === now.toDateString()
            // сегодня — со следующего получаса, иначе с 10:00; всегда на час
            var startDefault = isToday
                ? new Date(now.getFullYear(), now.getMonth(), now.getDate(), now.getHours(),
                           now.getMinutes() > 30 ? 60 : 30)
                : new Date(base.getFullYear(), base.getMonth(), base.getDate(), 10, 0)
            titleField.text = ""
            dateField.text = panelFmtDate(isToday ? now : base)
            startField.text = panelFmtTime(startDefault)
            endField.text = panelFmtTime(new Date(startDefault.getTime() + 3600 * 1000))
            placeField.text = ""
            notesField.text = ""
        }
        open()
    }

    // Из разговора: речь шла о встрече — подставляем дату и время, человек правит и сохраняет
    function askProposal(dateStr, timeStr, title) {
        ev = null
        errorLabel.text = ""
        titleField.text = title
        dateField.text = dateStr
        startField.text = timeStr
        var parts = timeStr.split(":")
        var endTotal = parseInt(parts[0], 10) * 60 + parseInt(parts[1], 10) + 60  // встреча — на час
        endField.text = ("0" + (Math.floor(endTotal / 60) % 24)).slice(-2) + ":" + ("0" + (endTotal % 60)).slice(-2)
        placeField.text = ""
        notesField.text = ""
        open()
    }

    function panelFmtDate(d) {
        return ("0" + d.getDate()).slice(-2) + "." + ("0" + (d.getMonth() + 1)).slice(-2) + "." + d.getFullYear()
    }
    function panelFmtTime(d) { return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2) }

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 460
    modal: true
    closePolicy: Popup.CloseOnEscape   // клик мимо окна не должен терять только что введённое
    focus: true
    padding: 0
    Overlay.modal: Rectangle { color: Qt.rgba(0, 0, 0, Theme.dark ? 0.5 : 0.22) }
    enter: Transition {
        ParallelAnimation {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Theme.base; easing.type: Easing.BezierSpline; easing.bezierCurve: Theme.easeOut }
            NumberAnimation { property: "scale"; from: Theme.reduceMotion ? 1 : 0.96; to: 1; duration: Theme.base; easing.type: Easing.BezierSpline; easing.bezierCurve: Theme.easeOut }
        }
    }
    exit: Transition { NumberAnimation { property: "opacity"; to: 0; duration: Theme.fast } }
    onOpened: titleField.forceActiveFocus()

    // Esc при фокусе в поле: без этого лист не закрывался — Popup клавишу не видит
    Shortcut {
        sequences: ["Escape"]
        enabled: sheet.opened
        onActivated: sheet.close()
    }

    function commit() {
        var err = backend.saveEvent({
            uid: ev ? ev.uid : "",
            title: titleField.text,
            date: dateField.text,
            startTime: startField.text,
            endTime: endField.text,
            place: placeField.text,
            location: placeField.text,
            notes: notesField.text
        })
        if (err !== "") {
            errorLabel.text = err   // остаёмся в окне: человек правит и пробует снова
            return
        }
        close()
    }

    background: Bezel {}

    // поле ввода в стиле приложения: тёмное, с рамкой, которая загорается при фокусе
    component Field: TextField {
        color: Theme.text
        placeholderTextColor: Theme.textTertiary
        leftPadding: 12
        rightPadding: 12
        selectByMouse: true
        background: Rectangle {
            radius: 8
            color: Theme.core
            border.color: parent.activeFocus ? Theme.accent : Theme.shellLine
            border.width: 1
        }
    }

    contentItem: ColumnLayout {
        spacing: 12
        Item { Layout.preferredHeight: 14 }
        RowLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            spacing: 12
            Rectangle {
                width: 38; height: 38; radius: 19
                color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.16)
                Icon { anchors.centerIn: parent; name: "calendar"; size: 18; color: Theme.accent }
            }
            ColumnLayout {
                spacing: 1
                Text { text: ev ? "Встреча" : "Новая встреча"; font.pixelSize: 17; font.weight: Font.DemiBold; color: Theme.text }
                Text { text: sheet.foreign ? "Чужой календарь по ссылке — ведёт его владелец" : (ev ? "Можно всё поправить" : "Когда и о чём"); font.pixelSize: 12; color: Theme.textTertiary }
            }
        }

        GridLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            columns: 3
            columnSpacing: 8
            rowSpacing: 6

            Text { text: "Название"; font.pixelSize: 12; color: Theme.textTertiary; Layout.columnSpan: 3 }
            Field {
                id: titleField
                Layout.fillWidth: true
                Layout.columnSpan: 3
                readOnly: sheet.foreign
                placeholderText: "Планёрка с отделом"
            }

            Text { text: "Дата"; font.pixelSize: 12; color: Theme.textTertiary }
            Text { text: "Начало"; font.pixelSize: 12; color: Theme.textTertiary }
            Text { text: "Конец"; font.pixelSize: 12; color: Theme.textTertiary }
            Field {
                id: dateField
                Layout.fillWidth: true
                readOnly: sheet.foreign
                placeholderText: "21.12.2026"
            }
            Field {
                id: startField
                Layout.fillWidth: true
                readOnly: sheet.foreign
                placeholderText: "15:00"
            }
            Field {
                id: endField
                Layout.fillWidth: true
                readOnly: sheet.foreign
                placeholderText: "16:00"
            }

            Text { text: "Где"; font.pixelSize: 12; color: Theme.textTertiary; Layout.columnSpan: 3 }
            Field {
                id: placeField
                Layout.fillWidth: true
                Layout.columnSpan: 3
                readOnly: sheet.foreign
                placeholderText: "Ссылка или место — необязательно"
            }

            Text { text: "Заметки"; font.pixelSize: 12; color: Theme.textTertiary; Layout.columnSpan: 3 }
            ScrollView {
                Layout.fillWidth: true
                Layout.columnSpan: 3
                Layout.preferredHeight: 74
                TextArea {
                    id: notesField
                    wrapMode: TextEdit.Wrap
                    readOnly: sheet.foreign
                    color: Theme.text
                    placeholderText: "О чём договорились — необязательно"
                    placeholderTextColor: Theme.textTertiary
                    topPadding: 10
                    leftPadding: 12
                    background: Rectangle {
                        radius: 8
                        color: Theme.core
                        border.color: notesField.activeFocus ? Theme.accent : Theme.shellLine
                        border.width: 1
                    }
                }
            }
        }

        Text {
            id: errorLabel
            visible: text !== ""
            text: ""
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            font.pixelSize: 13
            color: Theme.danger
            wrapMode: Text.Wrap
        }

        Rectangle { Layout.fillWidth: true; height: 1; color: Theme.hairline }
        RowLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            Layout.bottomMargin: 18
            spacing: 10
            Text {
                visible: ev !== null && !sheet.foreign
                text: "Удалить"
                font.pixelSize: 14
                color: delHover.hovered ? Theme.danger : Theme.textTertiary
                padding: 6
                HoverHandler { id: delHover }
                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: {
                        if (ev && backend.removeEvent(ev.uid))   // не вышло — окно остаётся и показывает причину
                            sheet.close()
                    }
                }
            }
            Item { Layout.fillWidth: true }
            PillButton {
                text: "Отмена"
                onClicked: sheet.close()
            }
            PillButton {
                text: sheet.foreign ? "Понятно" : "Сохранить"
                variant: "primary"
                onClicked: sheet.foreign ? sheet.close() : sheet.commit()
            }
        }
    }
}
