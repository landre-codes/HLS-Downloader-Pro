import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../components"

// Termos de uso e aviso de privacidade. No primeiro uso (firstRun) exige
// aceite explícito; aberto pela aba Sobre, é apenas leitura.
Dialog {
    id: dialog

    property var appRoot: null
    property var strings: ({})
    property bool firstRun: false

    parent: appRoot ? appRoot.contentItem : null
    modal: true
    width: 680
    x: appRoot ? (appRoot.width - width) / 2 : 0
    y: appRoot ? (appRoot.height - height) / 2 : 0
    padding: 0
    standardButtons: Dialog.NoButton
    closePolicy: dialog.firstRun ? Popup.NoAutoClose : Popup.CloseOnEscape
    onOpened: acceptCheck.checked = false

    contentItem: AppDialogSurface {
        id: surface
        theme: dialog.appRoot ? dialog.appRoot.theme : null
        dialog: dialog
        appRoot: dialog.appRoot
        strings: dialog.strings
        title: dialog.strings.legal_title || ""
        subtitle: dialog.strings.legal_subtitle || ""
        iconSource: dialog.appRoot ? dialog.appRoot.iconPath("shield") : ""
        showCloseButton: !dialog.firstRun
        closeText: dialog.strings.legal_close_button || ""
        width: dialog.width
        height: implicitHeight
        contentSpacing: 10

        ScrollView {
            id: legalScroll
            Layout.fillWidth: true
            Layout.preferredHeight: 320
            clip: true
            rightPadding: 12
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            ScrollBar.vertical.policy: ScrollBar.AsNeeded
            contentWidth: availableWidth

            ColumnLayout {
                width: legalScroll.availableWidth
                spacing: 8

                Label {
                    Layout.fillWidth: true
                    text: dialog.strings.legal_terms_title || ""
                    font.pixelSize: 15
                    font.weight: Font.DemiBold
                    color: dialog.appRoot
                           ? dialog.appRoot.theme.text : "#1f2937"
                }
                Label {
                    Layout.fillWidth: true
                    text: dialog.strings.legal_terms_body || ""
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    lineHeight: 1.2
                    font.pixelSize: 13
                    color: dialog.appRoot
                           ? dialog.appRoot.theme.textSecondary : "#4f5862"
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 4
                    Layout.bottomMargin: 4
                    height: 1
                    color: dialog.appRoot
                           ? dialog.appRoot.theme.cardBorder : "#d8e1ee"
                }

                Label {
                    Layout.fillWidth: true
                    text: dialog.strings.legal_privacy_title || ""
                    font.pixelSize: 15
                    font.weight: Font.DemiBold
                    color: dialog.appRoot
                           ? dialog.appRoot.theme.text : "#1f2937"
                }
                Label {
                    Layout.fillWidth: true
                    text: dialog.strings.legal_privacy_body || ""
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    lineHeight: 1.2
                    font.pixelSize: 13
                    color: dialog.appRoot
                           ? dialog.appRoot.theme.textSecondary : "#4f5862"
                }
            }
        }

        RowLayout {
            visible: dialog.firstRun
            Layout.fillWidth: true
            spacing: 8
            AppCheckBox {
                id: acceptCheck
                objectName: "legalAcceptCheck"
                text: dialog.strings.legal_accept_check || ""
                font.pixelSize: 13
                Layout.fillWidth: true
            }
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 4
            spacing: 8
            Item { Layout.fillWidth: true }
            AppButton {
                visible: dialog.firstRun
                objectName: "legalDeclineButton"
                text: dialog.strings.legal_decline_button || ""
                variant: "secondary"
                dangerHover: true
                icon.source: dialog.appRoot
                             ? dialog.appRoot.iconPath("cancel") : ""
                icon.width: 15
                icon.height: 15
                display: AbstractButton.TextBesideIcon
                onClicked: Qt.quit()
            }
            AppButton {
                visible: dialog.firstRun
                objectName: "legalAcceptButton"
                text: dialog.strings.legal_accept_button || ""
                variant: "primary"
                enabled: acceptCheck.checked
                icon.source: dialog.appRoot
                             ? dialog.appRoot.iconPath("check") : ""
                icon.width: 15
                icon.height: 15
                display: AbstractButton.TextBesideIcon
                onClicked: {
                    bridge.acceptLegalTerms()
                    dialog.close()
                    if (dialog.appRoot && dialog.appRoot.afterLegalAccepted)
                        dialog.appRoot.afterLegalAccepted()
                }
            }
            AppButton {
                visible: !dialog.firstRun
                objectName: "legalCloseButton"
                text: dialog.strings.legal_close_button || ""
                variant: "secondary"
                onClicked: dialog.close()
            }
        }
    }
}
