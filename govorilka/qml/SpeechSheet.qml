import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// «Поправить реплику»: правка текста реплики своими словами — для осечек распознавания.
// Текст сохраняется в ленте и в файле транскрипта.
Popup {
    id: sheet
    property int row: -1

    function ask(index, text) {
        row = index
        field.text = text
        open()
    }

    // пришёл другой транскрипт: номер строки мог смениться — не правим вслепую
    Connections { target: backend; function onTranscriptInfoChanged() { if (sheet.opened) sheet.close() } }

    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 520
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
    onOpened: { field.forceActiveFocus(); field.selectAll() }

    // Esc при фокусе в поле: без этого лист не закрывался — Popup клавишу не видит
    Shortcut {
        sequences: ["Escape"]
        enabled: sheet.opened
        onActivated: sheet.close()
    }

    function commit() {
        if (row >= 0 && field.text.trim() !== "") backend.editSpeech(row, field.text)
        close()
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
                color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, Theme.dark ? 0.16 : 0.13)
                border.color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.4)
                Icon { anchors.centerIn: parent; name: "edit"; size: 18; color: Theme.accent }
            }
            ColumnLayout {
                spacing: 1
                Text { text: "Правка реплики"; font.pixelSize: 17; font.weight: Font.DemiBold; color: Theme.text }
                Text { text: "Осечка распознавания? Поправьте текст — он сохранится в файле"; font.pixelSize: 12; color: Theme.textTertiary }
            }
        }
        Rectangle {
            Layout.fillWidth: true
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            implicitHeight: 120
            radius: 14
            color: Theme.core
            border.color: field.activeFocus ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.6) : Theme.shellLine
            ScrollView {
                anchors.fill: parent
                anchors.margins: 2
                clip: true
                TextArea {
                    id: field
                    leftPadding: 12
                    rightPadding: 12
                    topPadding: 10
                    color: Theme.text
                    placeholderText: "Текст реплики"
                    placeholderTextColor: Theme.textTertiary
                    font.pixelSize: 14
                    selectByMouse: true
                    wrapMode: TextArea.Wrap
                    background: Item {}
                    Accessible.name: "Текст реплики"
                    Keys.onReturnPressed: (event) => { if (event.modifiers & Qt.ControlModifier) sheet.commit(); else event.accepted = false }
                    Keys.onEnterPressed: (event) => { if (event.modifiers & Qt.ControlModifier) sheet.commit(); else event.accepted = false }
                }
            }
        }
        Text {
            Layout.fillWidth: true
            Layout.leftMargin: 24
            Layout.rightMargin: 24
            wrapMode: Text.WordWrap
            text: "Правка попадёт в ленту и в файл транскрипта. Сохранить — Ctrl+Enter."
            font.pixelSize: 12
            lineHeight: 1.25
            color: Theme.textTertiary
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 20
            Layout.rightMargin: 20
            Layout.topMargin: 4
            spacing: 8
            Item { Layout.fillWidth: true }
            PillButton { text: "Отмена"; tip: "Закрыть, ничего не меняется"; onClicked: sheet.close() }
            PillButton { variant: "primary"; text: "Сохранить"; tip: "Сохранить реплику (Ctrl+Enter)"; iconName: "check"; onClicked: sheet.commit() }
        }
        Item { Layout.preferredHeight: 14 }
    }
}
