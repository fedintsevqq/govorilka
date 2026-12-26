import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// «Календарь»: месяц с точками встреч и список выбранного дня. Встречи хранятся на этом компьютере.
ColumnLayout {
    id: panel
    spacing: 10

    property var cursor: new Date()   // месяц, который смотрим
    property var selected: new Date() // выбранный день

    readonly property var monthNames: ["январь", "февраль", "март", "апрель", "май", "июнь",
                                       "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
    readonly property var monthGen: ["января", "февраля", "марта", "апреля", "мая", "июня",
                                     "июля", "августа", "сентября", "октября", "ноября", "декабря"]

    // встречи по дням: ключ «год-месяц-день» → список; пересобирается при любом изменении календаря
    property var byDay: {
        var map = {}
        var events = backend.calendarEvents
        for (var i = 0; i < events.length; i++) {
            var d = new Date(events[i].start)
            var key = d.getFullYear() + "-" + d.getMonth() + "-" + d.getDate()
            if (!map[key])
                map[key] = []
            map[key].push(events[i])
        }
        return map
    }

    // клетки месяца: неделя начинается с понедельника, полных недель всегда по числу в месяце
    property var cells: {
        var year = cursor.getFullYear()
        var month = cursor.getMonth()
        var offset = (new Date(year, month, 1).getDay() + 6) % 7
        var days = new Date(year, month + 1, 0).getDate()
        var total = Math.ceil((offset + days) / 7) * 7
        var list = []
        for (var i = 0; i < total; i++)
            list.push(new Date(year, month, 1 - offset + i))
        return list
    }

    function keyOf(d) { return d.getFullYear() + "-" + d.getMonth() + "-" + d.getDate() }
    function sameDay(a, b) {
        return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate()
    }
    function fmtDate(d) {
        return ("0" + d.getDate()).slice(-2) + "." + ("0" + (d.getMonth() + 1)).slice(-2) + "." + d.getFullYear()
    }
    function fmtTime(d) { return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2) }

    function shiftMonth(delta) {
        cursor = new Date(cursor.getFullYear(), cursor.getMonth() + delta, 1)
    }

    Item {
        Layout.fillWidth: true
        implicitHeight: 44

        // навигация по месяцам — ровно посередине панели
        RowLayout {
            anchors.centerIn: parent
            spacing: 4
            Item {   // зона клика стрелки больше самого глифа
                width: 34; height: 34
                HoverHandler { id: prevHover }
                Text {
                    anchors.centerIn: parent
                    text: "‹"
                    font.pixelSize: 24
                    color: prevHover.hovered ? Theme.accent : Theme.textSecondary
                }
                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: panel.shiftMonth(-1)
                }
                ToolTip.visible: prevHover.hovered
                ToolTip.text: "Предыдущий месяц"
            }
            Text {
                text: panel.monthNames[panel.cursor.getMonth()] + " " + panel.cursor.getFullYear()
                font.pixelSize: 17
                font.weight: Font.DemiBold
                color: Theme.text
                Layout.preferredWidth: 150
                horizontalAlignment: Text.AlignHCenter
            }
            Item {
                width: 34; height: 34
                HoverHandler { id: nextHover }
                Text {
                    anchors.centerIn: parent
                    text: "›"
                    font.pixelSize: 24
                    color: nextHover.hovered ? Theme.accent : Theme.textSecondary
                }
                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: panel.shiftMonth(1)
                }
                ToolTip.visible: nextHover.hovered
                ToolTip.text: "Следующий месяц"
            }
        }

        // действия — у правого края, как были
        RowLayout {
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            spacing: 2
            IconButton {
                iconName: "edit"
                tip: "Новая встреча"
                onClicked: sheet.ask(null, panel.selected)
            }
            IconButton {
                iconName: "folder"
                tip: "Календари по ссылке: Яндекс, Google, Outlook"
                onClicked: feedSheet.open()
            }
        }
    }

    GridLayout {
        Layout.fillWidth: true
        columns: 7
        columnSpacing: 2
        rowSpacing: 2
        Repeater {
            model: ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
            Text {
                text: modelData
                font.pixelSize: 12
                color: index > 4 ? Theme.textTertiary : Theme.textSecondary
                horizontalAlignment: Text.AlignHCenter
                Layout.fillWidth: true
                Layout.bottomMargin: 2
            }
        }
        Repeater {
            model: panel.cells
            delegate: Item {
                id: cell
                required property var modelData
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                readonly property date day: modelData
                readonly property bool otherMonth: day.getMonth() !== panel.cursor.getMonth()
                readonly property bool isSelected: panel.sameDay(day, panel.selected)
                readonly property bool isToday: panel.sameDay(day, new Date())
                readonly property var dayEvents: panel.byDay[panel.keyOf(day)] || []

                Rectangle {
                    anchors.fill: parent
                    anchors.margins: 1
                    radius: 8
                    color: cell.isSelected ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.16)
                           : hover.hovered ? Qt.rgba(1, 0.5, 0, Theme.dark ? 0.10 : 0.06) : "transparent"
                    border.width: cell.isToday && !cell.isSelected ? 1 : 0
                    border.color: Theme.accent
                    HoverHandler { id: hover }
                }
                Text {
                    anchors.centerIn: parent
                    anchors.verticalCenterOffset: -4
                    text: cell.day.getDate()
                    font.pixelSize: 14
                    font.weight: cell.isSelected || cell.isToday ? Font.DemiBold : Font.Normal
                    font.features: { "tnum": 1 }
                    color: cell.otherMonth ? Theme.textTertiary : Theme.text
                }
                Rectangle {   // точка: в этот день есть встречи
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.bottom: parent.bottom
                    anchors.bottomMargin: 6
                    width: 5; height: 5; radius: 2.5
                    visible: cell.dayEvents.length > 0
                    color: cell.isSelected ? Theme.accent : Theme.accentB
                }
                MouseArea {
                    anchors.fill: parent
                    onClicked: {
                        panel.selected = cell.day
                        if (cell.otherMonth)
                            panel.cursor = new Date(cell.day.getFullYear(), cell.day.getMonth(), 1)
                    }
                }
            }
        }
    }

    Rectangle { Layout.fillWidth: true; height: 1; color: Theme.hairline }

    Rectangle {   // волна 2 (Q4): карточка брифа — договорённости и задачи по прошлым созвонам
        visible: backend.briefText !== "" || backend.briefBusy
        Layout.fillWidth: true
        implicitHeight: briefCol.implicitHeight + 20
        radius: Theme.radiusCore
        color: Theme.core
        border.color: Theme.accent

        ColumnLayout {
            id: briefCol
            anchors.fill: parent
            anchors.margins: 10
            anchors.leftMargin: 14
            anchors.rightMargin: 14
            spacing: 6

            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Text {
                    text: "Бриф перед созвоном"
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                    color: Theme.text
                }
                Item { Layout.fillWidth: true }
                Text {
                    visible: backend.briefBusy
                    text: "Собираю по прошлым разговорам…"
                    font.pixelSize: Theme.fontMeta
                    color: Theme.textTertiary
                }
                IconButton { iconName: "close"; size: 28; visible: !backend.briefBusy; tip: "Скрыть бриф"; onClicked: backend.clearBrief() }
            }
            Text {
                visible: !backend.briefBusy
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: backend.briefText
                font.pixelSize: Theme.fontBody
                color: Theme.text
            }
            Repeater {
                model: backend.briefSources || []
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

    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        Text {
            text: "Встречи " + panel.selected.getDate() + " " + panel.monthGen[panel.selected.getMonth()]
            font.pixelSize: 15
            font.weight: Font.DemiBold
            color: Theme.text
        }
        Item { Layout.fillWidth: true }
        Text {
            text: "+ Встреча"
            font.pixelSize: 13
            color: addHover.hovered ? Theme.accentB : Theme.accent
            padding: 4
            HoverHandler { id: addHover }
            MouseArea {   // TapHandler здесь не получал кликов — месяц и кнопки проверены вживую
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: sheet.ask(null, panel.selected)
            }
        }
    }

    Flickable {
        Layout.fillWidth: true
        Layout.fillHeight: true
        contentHeight: agenda.implicitHeight
        clip: true
        ColumnLayout {
            id: agenda
            width: parent.width
            spacing: 2
            Repeater {
                model: panel.byDay[panel.keyOf(panel.selected)] || []
                delegate: Item {
                    id: row
                    required property var modelData
                    Layout.fillWidth: true
                    implicitHeight: 46
                    readonly property var ev: modelData
                    Rectangle {
                        anchors.fill: parent
                        radius: 8
                        color: rowHover.hovered ? Qt.rgba(1, 0.5, 0, Theme.dark ? 0.10 : 0.06) : "transparent"
                        HoverHandler { id: rowHover }
                    }
                    MouseArea {   // волна 2 (Q4): объявлена до RowLayout — кнопки строки (Бриф) получают клик первыми
                        id: rowMouse
                        anchors.fill: parent
                        onClicked: (mouse) => {
                            // клик ровно по ссылке — открываем страницу; по остальной строке — карточку встречи
                            if (linkLabel.visible && linkLabel.isLink
                                    && linkLabel.contains(linkLabel.mapFromItem(rowMouse, mouse.x, mouse.y))) {
                                Qt.openUrlExternally(linkLabel.text)
                            } else {
                                sheet.ask(row.ev, panel.selected)
                            }
                        }
                    }
                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 10
                        spacing: 12
                        Text {
                            text: {
                                var s = new Date(row.ev.start)
                                var e = new Date(row.ev.end)
                                return panel.fmtTime(s) + "–" + panel.fmtTime(e)
                            }
                            font.pixelSize: 13
                            font.features: { "tnum": 1 }
                            color: Theme.textSecondary
                            Layout.minimumWidth: 92
                        }
                        Text {
                            text: row.ev.title
                            elide: Text.ElideRight
                            font.pixelSize: 14
                            color: Theme.text
                            Layout.fillWidth: true
                        }
                        Text {
                            id: linkLabel
                            // ссылка выглядит ссылкой и открывается по клику; обычное место — как раньше
                            readonly property bool isLink: row.ev.location.indexOf("http://") === 0
                                                        || row.ev.location.indexOf("https://") === 0
                            text: row.ev.location
                            visible: row.ev.location !== ""
                            elide: Text.ElideRight
                            font.pixelSize: 13
                            font.underline: isLink
                            color: isLink ? Theme.accent : Theme.textTertiary
                            Layout.maximumWidth: 160
                        }
                        PillButton {   // волна 2 (Q4): бриф перед созвоном по прошлым разговорам
                            text: "Бриф"
                            iconName: "sparkle"
                            implicitHeight: 30
                            enabled: !backend.briefBusy
                            tip: "Договорённости и открытые задачи с этими людьми из прошлых созвонов"
                            onClicked: backend.makeBrief(row.ev.uid)
                        }
                    }
                }
            }
            Text {
                visible: (panel.byDay[panel.keyOf(panel.selected)] || []).length === 0
                text: "В этот день встреч нет"
                font.pixelSize: 14
                color: Theme.textTertiary
                Layout.topMargin: 6
                Layout.leftMargin: 4
            }
        }
    }

    EventSheet { id: sheet }
    FeedSheet { id: feedSheet }
}
