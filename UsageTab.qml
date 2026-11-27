import QtQuick
import qs.Commons
import qs.Ui

// Multi-window Usage analytics tab (Today / MTD / 7D / 30D / 6M / 1Y)
// powered by mtd_spend.py --windows. All dynamic Text elements use Text.PlainText.
Column {
  id: root

  required property var windowsData
  property bool loading: false
  property color foreground: Color.foreground
  property color dimForeground: Qt.darker(foreground, 1.55)
  property string fontFamily: Style.font.family

  property string selectedWindow: "mtd"
  property string selectedProvider: ""
  property bool modelsExpanded: false

  spacing: Style.space(14)

  onSelectedWindowChanged: modelsExpanded = false
  onSelectedProviderChanged: modelsExpanded = false

  readonly property var windowOptions: [
    { value: "today", label: "Today" },
    { value: "mtd", label: "MTD" },
    { value: "7d", label: "7D" },
    { value: "30d", label: "30D" },
    { value: "6m", label: "6M" },
    { value: "1y", label: "1Y" }
  ]

  readonly property var currentWindow: {
    if (!windowsData || !windowsData.windows) return null
    return windowsData.windows[selectedWindow] || windowsData.windows["mtd"] || null
  }

  readonly property var providerOptions: {
    var out = [{ value: "", label: "All" }]
    var provs = currentWindow && currentWindow.providers ? currentWindow.providers : []
    for (var i = 0; i < provs.length; i++) {
      if (provs[i] && provs[i].id)
        out.push({ value: String(provs[i].id), label: String(provs[i].name || provs[i].id) })
    }
    return out
  }

  readonly property var activeSummary: {
    if (!currentWindow) return null
    if (selectedProvider === "") return currentWindow
    var provs = currentWindow.providers || []
    for (var i = 0; i < provs.length; i++) {
      if (provs[i] && provs[i].id === selectedProvider) return provs[i]
    }
    return null
  }

  readonly property var visibleProviders: {
    if (!currentWindow || !currentWindow.providers) return []
    if (selectedProvider === "") return currentWindow.providers
    var out = []
    for (var i = 0; i < currentWindow.providers.length; i++) {
      if (currentWindow.providers[i].id === selectedProvider) out.push(currentWindow.providers[i])
    }
    return out
  }

  readonly property var visibleModels: {
    if (!currentWindow || !currentWindow.models) return []
    var all = currentWindow.models
    if (selectedProvider === "") return all
    var out = []
    for (var i = 0; i < all.length; i++) {
      if (all[i] && all[i].provider === selectedProvider) out.push(all[i])
    }
    return out
  }

  readonly property var shownModels: modelsExpanded ? visibleModels : visibleModels.slice(0, 5)
  readonly property var days: currentWindow && currentWindow.days ? currentWindow.days : []
  readonly property var chartProviderIds: {
    if (selectedProvider !== "") return [selectedProvider]
    var ids = []
    var provs = currentWindow && currentWindow.providers ? currentWindow.providers : []
    for (var i = 0; i < provs.length; i++) ids.push(provs[i].id)
    return ids
  }

  readonly property real chartMax: {
    var max = 0
    for (var i = 0; i < days.length; i++) {
      var sum = 0
      var pmap = days[i] && days[i].providers ? days[i].providers : {}
      for (var j = 0; j < chartProviderIds.length; j++) sum += Number(pmap[chartProviderIds[j]] || 0)
      if (sum > max) max = sum
    }
    return max
  }

  readonly property var breakdown: activeSummary && activeSummary.breakdown ? activeSummary.breakdown : ({})
  readonly property real breakdownTotal: Number(breakdown.input || 0) + Number(breakdown.cacheRead || 0)
    + Number(breakdown.cacheWrite || 0) + Number(breakdown.output || 0)

  function providerColor(id) {
    if (id === "claude") return "#d97757"
    if (id === "codex") return "#10a37f"
    if (id === "agy") return "#7aa2f7"
    if (id === "fireworks") return "#a855f7"
    return Color.accent
  }

  function compactNumber(n) {
    var v = Number(n || 0)
    if (!isFinite(v) || v <= 0) return "0"
    if (v >= 1e9) return (v / 1e9).toFixed(1) + "B"
    if (v >= 1e6) return (v / 1e6).toFixed(1) + "M"
    if (v >= 1e3) return (v / 1e3).toFixed(1) + "K"
    return String(Math.round(v))
  }

  function formatUsd(n) {
    var v = Number(n || 0)
    if (!isFinite(v) || v < 0) v = 0
    var parts = v.toFixed(2).split(".")
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",")
    return "$" + parts.join(".")
  }

  function shareText(val, total) {
    return total > 0 ? Math.round(100 * Number(val || 0) / total) + "%" : "0%"
  }

  function dayLabel(iso) {
    var parts = String(iso || "").split("-")
    return parts.length === 3 ? Number(parts[1]) + "/" + Number(parts[2]) : ""
  }

  function stackOffset(dayObj, ids, idx) {
    var sum = 0
    var pmap = dayObj && dayObj.providers ? dayObj.providers : {}
    for (var i = 0; i < idx; i++) sum += Number(pmap[ids[i]] || 0)
    return sum
  }

  component Chip: Rectangle {
    id: chip
    signal clicked()
    property string label: ""
    property bool selected: false
    implicitWidth: chipText.implicitWidth + Style.space(14)
    implicitHeight: chipText.implicitHeight + Style.space(8)
    radius: Style.cornerRadius
    color: selected
      ? Qt.rgba(Color.accent.r, Color.accent.g, Color.accent.b, 0.22)
      : (chipMouse.containsMouse ? Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.1) : Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.05))
    border.width: selected ? 1 : 0
    border.color: Color.accent

    Text {
      id: chipText
      anchors.centerIn: parent
      textFormat: Text.PlainText
      text: chip.label
      color: chip.selected ? root.foreground : root.dimForeground
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      font.bold: chip.selected
    }

    MouseArea {
      id: chipMouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onClicked: chip.clicked()
    }
  }

  component StatCell: Column {
    id: cell
    required property string label
    required property string value
    spacing: Style.space(2)

    Text {
      textFormat: Text.PlainText
      text: cell.value
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.body
      font.bold: true
    }

    Text {
      textFormat: Text.PlainText
      text: cell.label
      color: root.dimForeground
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }
  }

  // Window selector
  Flow {
    width: parent.width
    spacing: Style.space(6)
    Repeater {
      model: root.windowOptions
      Chip {
        required property var modelData
        label: modelData.label
        selected: root.selectedWindow === modelData.value
        onClicked: root.selectedWindow = modelData.value
      }
    }
  }

  // Provider filter
  Flow {
    visible: root.providerOptions.length > 2
    width: parent.width
    spacing: Style.space(6)
    Repeater {
      model: root.providerOptions
      Chip {
        required property var modelData
        label: modelData.label
        selected: root.selectedProvider === modelData.value
        onClicked: root.selectedProvider = modelData.value
      }
    }
  }

  Text {
    visible: root.loading && !root.activeSummary
    width: parent.width
    textFormat: Text.PlainText
    text: "Loading usage history…"
    color: root.dimForeground
    font.family: root.fontFamily
    font.pixelSize: Style.font.caption
  }

  // Summary metrics
  Flow {
    visible: !!root.activeSummary
    width: parent.width
    spacing: Style.space(18)

    StatCell { label: "est. spend"; value: root.formatUsd(root.activeSummary ? root.activeSummary.costUsd : 0) }
    StatCell { label: "tokens"; value: root.compactNumber(root.activeSummary ? root.activeSummary.tokens : 0) }
    StatCell { label: "output"; value: root.compactNumber(root.activeSummary ? root.activeSummary.output : 0) }
    StatCell { label: "cache hit"; value: Math.round(100 * Number(root.activeSummary ? root.activeSummary.cacheHit : 0)) + "%" }
  }

  // Stacked daily/weekly chart
  Column {
    visible: root.days.length > 0 && root.chartMax > 0
    width: parent.width
    spacing: Style.space(4)

    Item {
      width: parent.width
      height: Style.space(64)

      Row {
        id: barsRow
        anchors.fill: parent
        spacing: Style.space(2)

        Repeater {
          model: root.days
          Item {
            id: dayCol
            required property var modelData
            width: Math.max(2, (barsRow.width - barsRow.spacing * Math.max(0, root.days.length - 1)) / Math.max(1, root.days.length))
            height: barsRow.height

            Repeater {
              model: root.chartProviderIds
              Rectangle {
                required property string modelData
                required property int index
                readonly property real val: Number(dayCol.modelData && dayCol.modelData.providers ? (dayCol.modelData.providers[modelData] || 0) : 0)
                width: dayCol.width
                height: val > 0 ? Math.max(2, val / Math.max(1, root.chartMax) * dayCol.height) : 0
                y: dayCol.height - (root.stackOffset(dayCol.modelData, root.chartProviderIds, index) / Math.max(1, root.chartMax) * dayCol.height) - height
                visible: val > 0
                radius: 1
                color: root.providerColor(modelData)
              }
            }
          }
        }
      }
    }

    Item {
      width: parent.width
      height: axisLeft.implicitHeight

      Text {
        id: axisLeft
        textFormat: Text.PlainText
        anchors.left: parent.left
        text: root.days.length > 0 ? root.dayLabel(root.days[0].date) : ""
        color: root.dimForeground
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
      }

      Text {
        textFormat: Text.PlainText
        anchors.horizontalCenter: parent.horizontalCenter
        text: root.days.length > 2 ? root.dayLabel(root.days[Math.floor(root.days.length / 2)].date) : ""
        color: root.dimForeground
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
      }

      Text {
        textFormat: Text.PlainText
        anchors.right: parent.right
        text: "now"
        color: root.dimForeground
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
      }
    }
  }

  // Tokens by tool
  Column {
    visible: root.visibleProviders.length > 0
    width: parent.width
    spacing: Style.space(6)

    Text {
      textFormat: Text.PlainText
      text: "By provider"
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      font.bold: true
    }

    Repeater {
      model: root.visibleProviders
      Item {
        required property var modelData
        width: parent.width
        implicitHeight: Math.max(pName.implicitHeight, pVal.implicitHeight)

        Rectangle {
          id: pDot
          anchors.left: parent.left
          anchors.verticalCenter: parent.verticalCenter
          width: Style.space(7)
          height: width
          radius: width / 2
          color: root.providerColor(modelData.id)
        }

        Text {
          id: pName
          textFormat: Text.PlainText
          anchors.left: pDot.right
          anchors.leftMargin: Style.space(8)
          anchors.right: pVal.left
          anchors.rightMargin: Style.space(8)
          anchors.verticalCenter: parent.verticalCenter
          text: String(modelData.name || modelData.id)
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }

        Text {
          id: pVal
          textFormat: Text.PlainText
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          text: root.formatUsd(modelData.costUsd) + " · " + root.compactNumber(modelData.tokens)
          color: root.dimForeground
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
        }
      }
    }
  }

  // Models breakdown
  Column {
    visible: root.shownModels.length > 0
    width: parent.width
    spacing: Style.space(5)

    Text {
      textFormat: Text.PlainText
      text: "Models"
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      font.bold: true
    }

    Repeater {
      model: root.shownModels
      Item {
        required property var modelData
        width: parent.width
        implicitHeight: Math.max(mName.implicitHeight, mVal.implicitHeight)

        Rectangle {
          id: mDot
          anchors.left: parent.left
          anchors.verticalCenter: parent.verticalCenter
          width: Style.space(6)
          height: width
          radius: width / 2
          color: root.providerColor(modelData.provider)
        }

        Text {
          id: mName
          textFormat: Text.PlainText
          anchors.left: mDot.right
          anchors.leftMargin: Style.space(8)
          anchors.right: mVal.left
          anchors.rightMargin: Style.space(8)
          anchors.verticalCenter: parent.verticalCenter
          text: String(modelData.name || "unknown")
          color: root.dimForeground
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }

        Text {
          id: mVal
          textFormat: Text.PlainText
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          text: root.formatUsd(modelData.costUsd) + " · " + root.compactNumber(modelData.tokens)
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
        }
      }
    }

    Text {
      visible: root.visibleModels.length > 5
      textFormat: Text.PlainText
      text: root.modelsExpanded ? "• Show less" : ("• +" + (root.visibleModels.length - 5) + " more models")
      color: root.dimForeground
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption

      MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onClicked: root.modelsExpanded = !root.modelsExpanded
      }
    }
  }

  // Token breakdown
  Column {
    visible: root.breakdownTotal > 0
    width: parent.width
    spacing: Style.space(4)

    Text {
      textFormat: Text.PlainText
      text: "Token breakdown"
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      font.bold: true
    }

    Repeater {
      model: [
        { key: "input", label: "Input" },
        { key: "cacheRead", label: "Cache read" },
        { key: "cacheWrite", label: "Cache write" },
        { key: "output", label: "Output" }
      ]
      Item {
        required property var modelData
        width: parent.width
        implicitHeight: Math.max(bLabel.implicitHeight, bVal.implicitHeight)

        Text {
          id: bLabel
          textFormat: Text.PlainText
          anchors.left: parent.left
          anchors.verticalCenter: parent.verticalCenter
          text: modelData.label
          color: root.dimForeground
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
        }

        Text {
          id: bVal
          textFormat: Text.PlainText
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          text: {
            var val = Number(root.breakdown[modelData.key] || 0)
            return root.compactNumber(val) + " · " + root.shareText(val, root.breakdownTotal)
          }
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
        }
      }
    }
  }
}
