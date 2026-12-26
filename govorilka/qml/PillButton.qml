import QtQuick
import QtQuick.Controls

// Кнопка-пилюля. У главной кнопки иконка сидит в собственном кружке у правого края
// и чуть смещается при наведении — «кнопка в кнопке».
AbstractButton {
    id: control
    property string iconName: ""
    property string variant: "ghost"   // primary / ghost / danger
    property string tip: ""              // подсказка при наведении: что сделает кнопка
    readonly property bool primary: variant === "primary"
    readonly property bool trailing: primary && iconName !== ""
    implicitHeight: 44
    readonly property bool leadingIcon: iconName !== "" && !trailing
    readonly property int leftPad: trailing ? 20 : 14
    readonly property int rightPad: trailing ? 6 : 14
    readonly property int extras: (leadingIcon ? 18 + 8 : 0) + (trailing ? 10 + 32 : 0)
    // ширина считается от текста при обычном шрифте (образец probe, а не label — иначе петля:
    // ширина кнопки влияет на подгонку шрифта, а подгонка — на ширину кнопки)
    implicitWidth: leftPad + extras + probe.implicitWidth + rightPad
    focusPolicy: Qt.TabFocus
    hoverEnabled: true
    Accessible.name: text

    background: Rectangle {
        radius: height / 2
        color: control.variant === "danger" ? Theme.recordSoft
             : (control.down ? Theme.pressed : control.hovered ? Theme.hover : Theme.shell)
        border.color: control.visualFocus ? Theme.accent : (control.primary ? "transparent" : Theme.shellLine)
        border.width: control.visualFocus ? 1.5 : 1
        Rectangle {   // градиент главной кнопки
            anchors.fill: parent
            radius: parent.radius
            visible: control.primary
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0; color: Theme.accentA }
                GradientStop { position: 1; color: Theme.accentB }
            }
        }
        Rectangle {   // мягкая подсветка главной кнопки при наведении
            anchors.fill: parent
            radius: parent.radius
            color: Theme.fgAccent
            opacity: control.primary && control.hovered && !control.down ? 0.10 : 0
            Behavior on opacity { NumberAnimation { duration: Theme.fast } }
        }
    }
    contentItem: Item {
        Row {
            id: row
            anchors.verticalCenter: parent.verticalCenter
            // у главной кнопки текст слева, а кружок со значком справа; у обычной — всё по центру,
            // даже если раскладка растянула кнопку шире подписи
            x: control.trailing ? control.leftPad : Math.max(control.leftPad, (parent.width - width) / 2)
            spacing: control.trailing ? 10 : 8
            Icon {
                visible: control.iconName !== "" && !control.trailing
                anchors.verticalCenter: parent.verticalCenter
                name: control.iconName
                size: 18
                color: control.variant === "danger" ? Theme.record : Theme.text
            }
            Text {   // невидимый образец: ширина подписи при обычном шрифте — чтобы подгонять размер без зацикливания
                id: probe
                visible: false
                text: control.text
                font.pixelSize: Theme.fontBody
                font.weight: Font.DemiBold
            }
            Text {
                id: label
                anchors.verticalCenter: parent.verticalCenter
                readonly property int avail: Math.max(0, control.width - control.leftPad - control.extras - control.rightPad)
                width: Math.min(implicitWidth, avail)
                elide: Text.ElideRight
                text: control.text
                // подпись должна помещаться целиком: не влезает — шрифт чуть меньше, но не мельче11
                font.pixelSize: probe.implicitWidth <= avail
                    ? Theme.fontBody
                    : Math.max(11, Math.floor(Theme.fontBody * avail / Math.max(1, probe.implicitWidth)))
                font.weight: Font.DemiBold
                color: control.primary ? Theme.fgAccent : (control.variant === "danger" ? Theme.record : Theme.text)
            }
            Rectangle {   // иконка в своём кружке
                visible: control.trailing
                anchors.verticalCenter: parent.verticalCenter
                width: 32; height: 32; radius: 16
                color: Qt.rgba(Theme.fgAccent.r, Theme.fgAccent.g, Theme.fgAccent.b, 0.16)
                scale: control.hovered ? 1.06 : 1
                Behavior on scale { NumberAnimation { duration: Theme.base; easing.type: Easing.BezierSpline; easing.bezierCurve: Theme.easeOut } }
                Icon {
                    anchors.centerIn: parent
                    anchors.horizontalCenterOffset: control.hovered ? 1.5 : 0
                    name: control.iconName
                    size: 16
                    color: Theme.fgAccent
                    Behavior on anchors.horizontalCenterOffset { NumberAnimation { duration: Theme.base; easing.type: Easing.BezierSpline; easing.bezierCurve: Theme.easeOut } }
                }
            }
        }
    }
    opacity: enabled ? 1 : 0.45   // недоступная кнопка не должна выглядеть как обычная
    scale: down ? 0.97 : 1
    Behavior on scale { NumberAnimation { duration: Theme.fast; easing.type: Easing.BezierSpline; easing.bezierCurve: Theme.easeOut } }
    // подсказка: своя, а если подпись не влезла — хотя бы полный текст кнопки
    Tip { text: control.tip !== "" ? control.tip : (label.truncated ? control.text : ""); shown: control.hovered || control.visualFocus }
}
