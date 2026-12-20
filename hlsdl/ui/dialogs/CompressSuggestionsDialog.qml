import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../components"

// Sugestões de compressão: estimativa de economia por codec em linhas
// destacadas, com o mesmo cabeçalho e ações dos demais diálogos.
Dialog {
    id: dialog

    property var appRoot: null
    property var strings: ({})

    parent: appRoot ? appRoot.contentItem : null
    modal: true
    width: 540
    x: appRoot ? (appRoot.width - width) / 2 : 0
    y: appRoot ? (appRoot.height - height) / 2 : 0
    padding: 0
    standardButtons: Dialog.NoButton
    closePolicy: Popup.CloseOnEscape

    function estimate(codec) {
        return dialog.appRoot ? dialog.appRoot.estimateSaving(codec) : 0
    }

    contentItem: AppDialogSurface {
        id: surface
        theme: dialog.appRoot ? dialog.appRoot.theme : null
        dialog: dialog
        appRoot: dialog.appRoot
        strings: dialog.strings
        title: dialog.strings.compress_suggestions || ""
        iconSource: dialog.appRoot ? dialog.appRoot.iconPath("info") : ""
        showCloseButton: true
        closeText: dialog.strings.dlg_error_close || ""
        width: dialog.width
        height: implicitHeight
        contentSpacing: 8

        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 44
            radius: 8
            color: dialog.appRoot ? dialog.appRoot.theme.cardBg : "#ffffff"
            border.width: 1
            border.color: dialog.appRoot
                          ? dialog.appRoot.theme.cardBorder : "#d8e1ee"
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 12
                anchors.rightMargin: 12
                spacing: 8
                Label {
                    Layout.fillWidth: true
                    text: dialog.strings.compress_best_saving || ""
                    wrapMode: Text.Wrap
                    font.pixelSize: 14
                }
                Label {
                    text: "≈ -" + dialog.estimate("av1") + "%"
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                    color: dialog.appRoot
                           ? dialog.appRoot.theme.successText : "#15803d"
                }
            }
        }
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 44
            radius: 8
            color: dialog.appRoot ? dialog.appRoot.theme.cardBg : "#ffffff"
            border.width: 1
            border.color: dialog.appRoot
                          ? dialog.appRoot.theme.cardBorder : "#d8e1ee"
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 12
                anchors.rightMargin: 12
                spacing: 8
                Label {
                    Layout.fillWidth: true
                    text: dialog.strings.compress_best_balance || ""
                    wrapMode: Text.Wrap
                    font.pixelSize: 14
                }
                Label {
                    text: "≈ -" + dialog.estimate("hevc") + "%"
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                    color: dialog.appRoot
                           ? dialog.appRoot.theme.successText : "#15803d"
                }
            }
        }
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 44
            radius: 8
            color: dialog.appRoot ? dialog.appRoot.theme.cardBg : "#ffffff"
            border.width: 1
            border.color: dialog.appRoot
                          ? dialog.appRoot.theme.cardBorder : "#d8e1ee"
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 12
                anchors.rightMargin: 12
                spacing: 8
                Label {
                    Layout.fillWidth: true
                    text: dialog.strings.compress_best_compat || ""
                    wrapMode: Text.Wrap
                    font.pixelSize: 14
                }
                Label {
                    text: "≈ -" + dialog.estimate("h264") + "%"
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                    color: dialog.appRoot
                           ? dialog.appRoot.theme.successText : "#15803d"
                }
            }
        }
        Label {
            Layout.fillWidth: true
            text: dialog.strings.compress_estimate_tip || ""
            wrapMode: Text.Wrap
            font.pixelSize: 11
            color: dialog.appRoot
                   ? dialog.appRoot.theme.textSecondary : "#4f5862"
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 4
            spacing: 8
            Item { Layout.fillWidth: true }
            AppButton {
                text: dialog.strings.dlg_error_close || ""
                variant: "secondary"
                dangerHover: true
                icon.source: dialog.appRoot
                             ? dialog.appRoot.iconPath("cancel") : ""
                icon.width: 15
                icon.height: 15
                display: AbstractButton.TextBesideIcon
                onClicked: dialog.close()
            }
        }
    }
}
