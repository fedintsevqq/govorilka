import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// «Календари»: подключаем чужие календари — по ссылке .ics или с логином и паролем (CalDAV).
Popup {
    id: sheet

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 500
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

    function connectByLink() {
        var err = backend.addCalendarFeed(urlField.text)
        errorLabel.text = err
        if (err === "")
            urlField.text = ""
    }

    function connectCaldav() {
        var err = backend.addCaldav(davUrlField.text, davUserField.text, davPassField.text)
        errorLabel.text = err
        if (err === "") {
            davUrlField.text = ""
            davUserField.text = ""
            davPassField.text = ""
        }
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
                Text { text: "Чужие календари"; font.pixelSize: 17; font.weight: Font.DemiBold; color: Theme.text }
                Text {
                    text: "Яндекс, Google, Outlook, iCloud и рабочие календари"
                    font.pixelSize: 12
                    color: Theme.textTertiary
                }
            }
        }

        ColumnLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            spacing: 6
            visible: backend.calendarFeeds.length + backend.caldavList.length > 0
            Text { text: "Подключено:"; font.pixelSize: 12; color: Theme.textTertiary }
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
                        color: off1Hover.hovered ? Theme.danger : Theme.textTertiary
                        font.pixelSize: 13
                        padding: 4
                        HoverHandler { id: off1Hover }
                        TapHandler { onTapped: backend.removeCalendarFeed(modelData) }
                    }
                }
            }
            Repeater {
                model: backend.caldavList
                delegate: RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Text {
                        text: modelData.url + "  ·  " + modelData.user
                        elide: Text.ElideMiddle
                        font.pixelSize: 13
                        color: Theme.textSecondary
                        Layout.fillWidth: true
                    }
                    Text {
                        text: "Отключить"
                        color: off2Hover.hovered ? Theme.danger : Theme.textTertiary
                        font.pixelSize: 13
                        padding: 4
                        HoverHandler { id: off2Hover }
                        TapHandler { onTapped: backend.removeCaldav(modelData.url) }
                    }
                }
            }
        }

        Rectangle { Layout.fillWidth: true; Layout.leftMargin: 24; Layout.rightMargin: 24; height: 1; color: Theme.hairline }

        // по ссылке .ics — как отдают Яндекс, Google и Outlook
        GridLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            columns: 2
            columnSpacing: 8
            rowSpacing: 6
            Text {
                text: "По ссылке (.ics)"
                font.pixelSize: 13
                font.weight: Font.DemiBold
                color: Theme.text
                Layout.columnSpan: 2
            }
            TextField {
                id: urlField
                Layout.fillWidth: true
                Layout.columnSpan: 2
                placeholderText: "https://…/calendar.ics"
                onAccepted: sheet.connectByLink()
            }
            Item { Layout.columnSpan: 2; Layout.preferredHeight: 0 }
        }
        RowLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            spacing: 8
            Button {
                text: "Подключить по ссылке"
                enabled: urlField.text.length > 0
                onClicked: sheet.connectByLink()
            }
            Item { Layout.fillWidth: true }
        }

        Rectangle { Layout.fillWidth: true; Layout.leftMargin: 24; Layout.rightMargin: 24; height: 1; color: Theme.hairline }

        // с логином и паролем — CalDAV: Яндекс, iCloud, Nextcloud, рабочие серверы
        ColumnLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            spacing: 6
            Text {
                text: "С логином и паролем (CalDAV)"
                font.pixelSize: 13
                font.weight: Font.DemiBold
                color: Theme.text
            }
            Text {
                text: "Пароль — обычно «пароль приложения» из настроек календаря"
                font.pixelSize: 12
                color: Theme.textTertiary
            }
            TextField {
                id: davUrlField
                Layout.fillWidth: true
                placeholderText: "https://caldav.yandex.ru/"
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                TextField {
                    id: davUserField
                    Layout.fillWidth: true
                    placeholderText: "Почта или логин"
                }
                TextField {
                    id: davPassField
                    Layout.fillWidth: true
                    placeholderText: "Пароль"
                    echoMode: TextInput.Password
                    onAccepted: sheet.connectCaldav()
                }
                Button {
                    text: "Подключить"
                    enabled: davUrlField.text.length > 0 && davUserField.text.length > 0 && davPassField.text.length > 0
                    onClicked: sheet.connectCaldav()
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
