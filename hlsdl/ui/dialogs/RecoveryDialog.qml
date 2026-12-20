import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../components"

// Avisos de recuperação na inicialização (journals/sidecars pendentes).
Dialog {
    id: dialog

    property var appRoot
    property var strings
    property var backend

    parent: appRoot ? appRoot.contentItem : null
    modal: true
    width: 640
    x: appRoot ? (appRoot.width - width) / 2 : 0
    y: appRoot ? (appRoot.height - height) / 2 : 0
    padding: 0
    standardButtons: Dialog.NoButton
    closePolicy: Popup.CloseOnEscape

    contentItem: AppDialogSurface {
        id: surface
        theme: dialog.appRoot ? dialog.appRoot.theme : null
        dialog: dialog
        appRoot: dialog.appRoot
        strings: dialog.strings
        title: dialog.strings.recovery_title || ""
        subtitle: dialog.strings.recovery_hint || ""
        iconSource: dialog.appRoot ? dialog.appRoot.iconPath("shield") : ""
        showCloseButton: true
        closeText: dialog.strings.recovery_dismiss || ""
        width: dialog.width
        height: implicitHeight
        contentSpacing: 8

        ScrollView {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(260, recoveryList.implicitHeight)
            visible: dialog.backend
                     && dialog.backend.recoveryMessages.length > 0
            clip: true
            rightPadding: 12
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ScrollBar.vertical.policy: ScrollBar.AsNeeded
            contentWidth: availableWidth

            ColumnLayout {
                id: recoveryList
                width: parent.width
                spacing: 6

                Repeater {
                    model: dialog.backend ? dialog.backend.recoveryMessages : []
                    delegate: Label {
                        Layout.fillWidth: true
                        text: "• " + modelData
                        wrapMode: Text.Wrap
                        font.pixelSize: 12
                        color: dialog.appRoot
                               ? dialog.appRoot.theme.text : "#1f2937"
                    }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 4
            spacing: 8
            Item { Layout.fillWidth: true }
            AppButton {
                text: dialog.strings.recovery_dismiss || ""
                variant: "secondary"
                dangerHover: true
                icon.source: dialog.appRoot
                             ? dialog.appRoot.iconPath("cancel") : ""
                icon.width: 15
                icon.height: 15
                display: AbstractButton.TextBesideIcon
                onClicked: {
                    dialog.close()
                    dialog.backend.clearRecoveryMessages()
                }
            }
        }
    }
}
