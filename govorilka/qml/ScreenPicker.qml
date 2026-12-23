import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// M1 шаг 4: что писать в видео — экран целиком в файл рядом с расшифровкой. Отмена или Escape —
// запись идёт без видео (AC-1.3): сигнал audioOnly, а не ошибка. Окна приложений перечислят
// нативные бэкенды (шаг 5); сейчас — только экраны.
Popup {
    id: picker
    signal chosen(int index, bool remember)
    signal audioOnly()

    function ask() {
        rememberBox.checked = false
        open()
    }

    function finish(index) {
        close()
        if (index >= 0) picker.chosen(index, rememberBox.checked)
        else picker.audioOnly()
    }

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 440
    modal: true
    closePolicy: Popup.NoAutoClose   // закрытие — только через выбор или «только звук»: мимо не теряем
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

    // Escape = «только звук»: запись начинается без видео, ошибок нет
    Shortcut {
        sequences: ["Escape"]
        enabled: picker.opened
        onActivated: picker.finish(-1)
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
                color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, Theme.dark ? 0.16 : 0.12)
                border.color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.4)
                Icon { anchors.centerIn: parent; name: "window"; size: 18; color: Theme.accent }
            }
            ColumnLayout {
                spacing: 1
                Text { text: "Что писать в видео?"; font.pixelSize: 17; font.weight: Font.DemiBold; color: Theme.text }
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Весь экран целиком — в файл рядом с расшифровкой."
                    font.pixelSize: 12; color: Theme.textTertiary
                }
            }
        }

        Repeater {
            model: backend.screens
            delegate: Rectangle {
                required property var modelData
                Layout.fillWidth: true
                Layout.leftMargin: 24
                Layout.rightMargin: 24
                implicitHeight: 48
                radius: 12
                color: screenMouse.containsMouse ? Theme.hover : Theme.core
                border.color: Theme.shellLine
                Accessible.name: modelData.label + " " + modelData.detail
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 14
                    anchors.rightMargin: 14
                    spacing: 10
                    Icon { name: "window"; size: 16; color: Theme.textSecondary }
                    Text {
                        Layout.fillWidth: true
                        text: modelData.label
                        elide: Text.ElideRight
                        font.pixelSize: 14
                        color: Theme.text
                    }
                    Text {
                        visible: !modelData.primary
                        text: modelData.detail
                        font.pixelSize: 12
                        color: Theme.textTertiary
                    }
                    Text {
                        visible: modelData.primary
                        text: (modelData.detail ? modelData.detail + " · " : "") + "главный"
                        font.pixelSize: 12
                        color: Theme.textSecondary
                    }
                }
                MouseArea {
                    id: screenMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: picker.finish(modelData.index)
                }
            }
        }

        RowLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            spacing: 10
            CheckBox { id: rememberBox; Accessible.name: "Всегда главный экран, не спрашивать" }
            ColumnLayout {
                spacing: 0
                Layout.fillWidth: true
                Text { text: "Всегда главный экран, не спрашивать"; font.pixelSize: 13; color: Theme.text }
                Text {
                    Layout.fillWidth: true
                    wrapMode: Text.WordWrap
                    text: "Сбросить можно в настройках, раздел «Запись»"
                    font.pixelSize: 12; color: Theme.textTertiary
                }
            }
        }

        RowLayout {
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            spacing: 10
            PillButton {
                text: "Только звук, без видео"
                tip: "Запись начнётся сразу, просто без видео (и по Escape)"
                implicitHeight: 36
                onClicked: picker.finish(-1)
            }
            Item { Layout.fillWidth: true }
        }
        Item { Layout.preferredHeight: 14 }
    }
}
