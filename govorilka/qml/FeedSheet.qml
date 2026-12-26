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
    onOpened: { errorLabel.text = ""; urlField.forceActiveFocus() }

    // Esc при фокусе в поле: без этого лист не закрывался — Popup клавишу не видит
    Shortcut {
        sequences: ["Escape"]
        enabled: sheet.opened
        onActivated: sheet.close()
    }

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
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: backend.removeCalendarFeed(modelData)
                        }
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
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: backend.removeCaldav(modelData.url)
                        }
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
            Field {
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
            PillButton {
                text: "Подключить по ссылке"
                variant: "primary"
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
            Field {
                id: davUrlField
                Layout.fillWidth: true
                placeholderText: "https://caldav.yandex.ru/"
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Field {
                    id: davUserField
                    Layout.fillWidth: true
                    placeholderText: "Почта или логин"
                }
                Field {
                    id: davPassField
                    Layout.fillWidth: true
                    placeholderText: "Пароль"
                    echoMode: TextInput.Password
                    onAccepted: sheet.connectCaldav()
                }
                PillButton {
                    text: "Подключить"
                    variant: "primary"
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
                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: backend.refreshFeeds()
                }
            }
            Item { Layout.fillWidth: true }
            PillButton {
                text: "Закрыть"
                onClicked: sheet.close()
            }
        }
    }
}
