import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../components"

// Erro de download/operação: cabeçalho no vocabulário dos demais diálogos,
// detalhes técnicos recolhíveis e ações compactas no corpo.
Dialog {
    id: dialog

    property var appRoot: null
    property var strings: ({})
    property string message: ""
    property bool detailsVisible: false

    parent: appRoot ? appRoot.contentItem : null
    modal: true
    width: 560
    x: appRoot ? (appRoot.width - width) / 2 : 0
    y: appRoot ? (appRoot.height - height) / 2 : 0
    padding: 0
    standardButtons: Dialog.NoButton
    closePolicy: Popup.CloseOnEscape
    onOpened: detailsVisible = false

    contentItem: AppDialogSurface {
        id: surface
        theme: dialog.appRoot ? dialog.appRoot.theme : null
        dialog: dialog
        appRoot: dialog.appRoot
        strings: dialog.strings
        title: dialog.strings.dlg_error || ""
        subtitle: dialog.strings.err_dialog_summary || ""
        iconSource: dialog.appRoot ? dialog.appRoot.iconPath("alert") : ""
        showCloseButton: true
        closeText: dialog.strings.dlg_error_close || ""
        width: dialog.width
        height: implicitHeight
        contentSpacing: 8

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            AppButton {
                text: dialog.detailsVisible
                      ? (dialog.strings.err_dialog_hide || "")
                      : (dialog.strings.err_dialog_details || "")
                variant: "tonal"
                size: "compact"
                onClicked: dialog.detailsVisible = !dialog.detailsVisible
            }
            Item { Layout.fillWidth: true }
            AppButton {
                text: dialog.strings.dlg_error_copy || ""
                variant: "secondary"
                size: "compact"
                icon.source: dialog.appRoot
                             ? dialog.appRoot.iconPath("copy") : ""
                icon.width: 15
                icon.height: 15
                display: AbstractButton.TextBesideIcon
                onClicked: {
                    bridge.copyLink(dialog.message)
                    dialog.close()
                }
            }
        }

        ScrollView {
            Layout.fillWidth: true
            Layout.preferredHeight: dialog.detailsVisible ? 170 : 0
            Layout.maximumHeight: dialog.detailsVisible ? 170 : 0
            visible: dialog.detailsVisible
            clip: true
            rightPadding: 12
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ScrollBar.vertical.policy: ScrollBar.AsNeeded
            contentWidth: availableWidth

            TextArea {
                id: detailsArea
                width: parent.width
                text: dialog.message
                readOnly: true
                selectByMouse: true
                wrapMode: TextArea.Wrap
                font.pixelSize: 12
                color: dialog.appRoot
                       ? dialog.appRoot.theme.textSecondary : "#4f5862"
                background: Rectangle {
                    radius: 6
                    color: dialog.appRoot
                           ? dialog.appRoot.theme.inputBg : "#e9eef2"
                    border.width: 1
                    border.color: dialog.appRoot
                                  ? dialog.appRoot.theme.inputBorder : "#c6d0d8"
                }
            }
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
