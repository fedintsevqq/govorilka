import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// «Календари по ссылке»: вставляем адрес .ics из Яндекса, Google, Outlook или корпоративного календаря.
Popup {
    id: sheet

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 480
    modal: true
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
    onOpened: { errorLabel.text = ""; urlField.forceActiveFocus() }

    function connect() {
        var err = backend.addCalendarFeed(urlField.text)
        if (err !== "") {
            errorLabel.text = err
            return
        }
        errorLabel.text = ""
        urlField.text = ""
    }

    background: Bezel {}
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
                Icon { anchors.centerIn: parent; name: "folder"; size: 18; color: Theme.accent }
            }
            ColumnLayout {
                spacing: 1
                Text { text: "Календари по ссылке"; font.pixelSize: 17; font.weight: Font.DemiBold; color: Theme.text }
                Text {
                    text: "Яндекс, Google, Outlook и рабочие календари отдают ссылку на файл .ics"
                    font.pixelSize: 12
                    color: Theme.textTertiary
                }
            }
        }

        ColumnLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            spacing: 4
            Text {
                visible: backend.calendarFeeds.length > 0
                text: "Подключено:"
                font.pixelSize: 12
                color: Theme.textTertiary
            }
            Repeater {
                model: backend.calendarFeeds
                delegate: RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Text {
                        text: modelData
                        elide: Text.ElideMiddle
                        font.pixelSize: 13
                        color: Theme.textSecondary
                        Layout.fillWidth: true
                    }
                    Text {
                        text: "Отключить"
                        color: offHover.hovered ? Theme.danger : Theme.textTertiary
                        font.pixelSize: 13
                        padding: 4
                        HoverHandler { id: offHover }
                        TapHandler { onTapped: backend.removeCalendarFeed(modelData) }
                    }
                }
            }
        }

        GridLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            columns: 2
            columnSpacing: 8
            TextField {
                id: urlField
                Layout.fillWidth: true
                placeholderText: "https://…/calendar.ics"
                onAccepted: sheet.connect()
            }
            Button {
                text: "Подключить"
                highlighted: true
                onClicked: sheet.connect()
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
                text: "Обновить сейчас"
                color: refreshHover.hovered ? Theme.accentB : Theme.accent
                font.pixelSize: 14
                padding: 6
                HoverHandler { id: refreshHover }
                TapHandler { onTapped: backend.refreshFeeds() }
            }
            Item { Layout.fillWidth: true }
            Button {
                text: "Закрыть"
                onClicked: sheet.close()
            }
        }
    }
}
