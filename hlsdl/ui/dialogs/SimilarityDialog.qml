import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../components"

// Busca de mídias similares no mesmo vocabulário visual da janela de Playlist.
// A lista fica em uma superfície com cabeçalho, ações compactas e rodapé.
Dialog {
    id: dialog

    property var appRoot: null
    property var strings: ({})
    property var backend: null

    parent: appRoot ? appRoot.contentItem : null
    modal: true
    width: appRoot ? Math.min(820, appRoot.width - 40) : 780
    height: appRoot ? Math.min(640, appRoot.height - 40) : 560
    x: appRoot ? (appRoot.width - width) / 2 : 0
    y: appRoot ? (appRoot.height - height) / 2 : 0
    padding: 0
    standardButtons: Dialog.NoButton
    closePolicy: Popup.CloseOnEscape
    objectName: "similarityDialog"

    function formatBytes(value) {
        var n = Number(value) || 0
        if (n <= 0)
            return "\u2014"
        var units = ["B", "KB", "MB", "GB", "TB"]
        var i = 0
        while (n >= 1024 && i < units.length - 1) {
            n /= 1024
            i++
        }
        return (i === 0 ? n.toFixed(0) : n.toFixed(1)) + " " + units[i]
    }

    contentItem: AppDialogSurface {
        id: dialogSurface
        objectName: "similarityDialogSurface"
        theme: dialog.appRoot ? dialog.appRoot.theme : null
        dialog: dialog
        appRoot: dialog.appRoot
        strings: dialog.strings
        title: dialog.strings.similar_title || ""
        subtitle: dialog.strings.similar_subtitle || ""
        iconSource: dialog.appRoot ? dialog.appRoot.iconPath("search") : ""
        showCloseButton: true
        closeText: dialog.strings.similar_close || ""
        resizable: true
        minDialogWidth: 680
        minDialogHeight: 420
        width: dialog.width
        height: dialog.height
        implicitWidth: dialog.width
        implicitHeight: dialog.height
        contentSpacing: 8

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Label {
                text: dialog.strings.similar_threshold || ""
                font.pixelSize: 13
                color: dialog.appRoot ? dialog.appRoot.theme.textSecondary : "#4f5862"
            }
            AppSpinBox {
                from: 50
                to: 100
                stepSize: 5
                value: dialog.backend ? dialog.backend.similarityThreshold : 80
                editable: true
                onValueChanged: if (dialog.backend
                                    && value !== dialog.backend.similarityThreshold)
                                    dialog.backend.setSimilarityThreshold(value)
                tipText: dialog.strings.similar_threshold_tip || ""
            }
            AppButton {
                text: dialog.strings.similar_scan_queue || ""
                variant: "tonal"
                size: "compact"
                enabled: dialog.backend && !dialog.backend.similarityBusy
                onClicked: dialog.backend.scanSimilarQueue()
            }
            AppButton {
                text: dialog.strings.similar_scan_folder || ""
                variant: "tonal"
                size: "compact"
                enabled: dialog.backend && !dialog.backend.similarityBusy
                onClicked: dialog.backend.scanSimilarFolder()
            }
            AppButton {
                text: dialog.strings.similar_cancel || ""
                variant: "secondary"
                size: "compact"
                enabled: dialog.backend && dialog.backend.similarityBusy
                onClicked: dialog.backend.cancelSimilarityScan()
            }
            Item { Layout.fillWidth: true }
            AppButton {
                text: dialog.strings.similar_clear || ""
                variant: "secondary"
                size: "compact"
                dangerHover: true
                enabled: dialog.backend
                         && dialog.backend.similarityGroups.length > 0
                onClicked: dialog.backend.clearSimilarityResults()
            }
        }

        ProgressBar {
            Layout.fillWidth: true
            from: 0
            to: 1
            value: dialog.backend && dialog.backend.similarityTotal > 0
                   ? dialog.backend.similarityProgress / dialog.backend.similarityTotal
                   : 0
            visible: dialog.backend && dialog.backend.similarityBusy
        }

        Label {
            Layout.fillWidth: true
            text: dialog.backend ? dialog.backend.similarityStatus : ""
            visible: text.length > 0
            wrapMode: Text.Wrap
            font.pixelSize: 11
            color: dialog.appRoot ? dialog.appRoot.theme.textSecondary : "#4f5862"
        }

        Label {
            Layout.fillWidth: true
            text: dialog.strings.similar_hint || ""
            wrapMode: Text.Wrap
            font.pixelSize: 11
            color: dialog.appRoot ? dialog.appRoot.theme.textMuted : "#68727d"
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 180
            radius: 8
            color: dialog.appRoot ? dialog.appRoot.theme.tableBg : "#f5f8fd"
            border.width: 1
            border.color: dialog.appRoot ? dialog.appRoot.theme.cardBorder : "#d8e1ee"
            clip: true

            ListView {
                id: similarList
                objectName: "similarityGroupList"
                anchors.fill: parent
                anchors.margins: 6
                clip: true
                model: dialog.backend ? dialog.backend.similarityGroups : []
                spacing: 8
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar {}

                delegate: Rectangle {
                    width: similarList.width
                    height: similarGroup.implicitHeight + 18
                    radius: 8
                    color: dialog.appRoot ? dialog.appRoot.theme.cardBg : "#ffffff"
                    border.color: dialog.appRoot ? dialog.appRoot.theme.cardBorder : "#d8e1ee"
                    border.width: 1

                    ColumnLayout {
                        id: similarGroup
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        anchors.margins: 9
                        spacing: 3

                        Label {
                            Layout.fillWidth: true
                            text: "#" + (index + 1) + "  \u00b7  " + modelData.score + "%  \u00b7  "
                                  + (dialog.strings.similar_method || "") + ": " + modelData.method
                            font.pixelSize: 12
                            font.bold: true
                            color: dialog.appRoot ? dialog.appRoot.theme.accentText : "#1d4ed8"
                        }

                        Repeater {
                            model: modelData.members
                            delegate: RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Label {
                                    Layout.fillWidth: true
                                    text: modelData.path
                                    elide: Text.ElideMiddle
                                    font.pixelSize: 11
                                    color: dialog.appRoot ? dialog.appRoot.theme.text : "#1f2937"
                                }
                                Label {
                                    text: dialog.formatBytes(modelData.size)
                                    font.pixelSize: 10
                                    color: dialog.appRoot ? dialog.appRoot.theme.textSecondary : "#4f5862"
                                }
                                AppToolButton {
                                    width: 26
                                    height: 24
                                    icon.source: dialog.appRoot
                                                 ? dialog.appRoot.iconPath("open")
                                                 : ""
                                    icon.width: 14
                                    icon.height: 14
                                    Accessible.name: dialog.strings.similar_open || ""
                                    tipText: dialog.strings.similar_open || ""
                                    onClicked: dialog.backend.openDownloadPath(modelData.path)
                                }
                            }
                        }
                    }
                }
            }

            Label {
                anchors.centerIn: parent
                width: parent.width - 32
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                visible: dialog.backend
                         && dialog.backend.similarityGroups.length === 0
                         && !dialog.backend.similarityBusy
                text: dialog.strings.similar_empty || ""
                color: dialog.appRoot ? dialog.appRoot.theme.textSecondary : "#4f5862"
                font.pixelSize: 12
            }
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 2
            spacing: 8
            Item { Layout.fillWidth: true }
            AppButton {
                text: dialog.strings.similar_close || ""
                variant: "secondary"
                dangerHover: true
                icon.source: dialog.appRoot ? dialog.appRoot.iconPath("cancel") : ""
                icon.width: 15
                icon.height: 15
                display: AbstractButton.TextBesideIcon
                onClicked: dialog.close()
            }
        }
    }
}
