import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../components"

// Limpeza seletiva de dados locais (logs, miniaturas, catálogo, fila,
// sidecars e avisos de recuperação). Downloads em andamento bloqueiam a ação.
Dialog {
    id: dialog

    property var appRoot: null
    property var strings: ({})
    readonly property bool anyChecked: cbLogs.checked || cbThumbs.checked
        || cbCatalog.checked || cbQueue.checked || cbSidecars.checked
        || cbRecovery.checked

    parent: appRoot ? appRoot.contentItem : null
    modal: true
    width: 560
    x: appRoot ? (appRoot.width - width) / 2 : 0
    y: appRoot ? (appRoot.height - height) / 2 : 0
    padding: 0
    standardButtons: Dialog.NoButton
    closePolicy: Popup.CloseOnEscape
    onOpened: {
        cbLogs.checked = true
        cbThumbs.checked = true
        cbCatalog.checked = true
        cbQueue.checked = true
        cbSidecars.checked = true
        cbRecovery.checked = true
    }

    contentItem: AppDialogSurface {
        id: surface
        theme: dialog.appRoot ? dialog.appRoot.theme : null
        dialog: dialog
        appRoot: dialog.appRoot
        strings: dialog.strings
        title: dialog.strings.clear_data_title || ""
        subtitle: dialog.strings.clear_data_subtitle || ""
        iconSource: dialog.appRoot ? dialog.appRoot.iconPath("shield") : ""
        showCloseButton: true
        closeText: dialog.strings.confirm_cancel || ""
        width: dialog.width
        height: implicitHeight
        contentSpacing: 6

        ColumnLayout {
            Layout.fillWidth: true
            spacing: 2
            AppCheckBox {
                id: cbLogs
                objectName: "clearDataLogs"
                text: dialog.strings.clear_data_logs || ""
                Layout.fillWidth: true
                font.pixelSize: 13
            }
            AppCheckBox {
                id: cbThumbs
                objectName: "clearDataThumbs"
                text: dialog.strings.clear_data_thumbnails || ""
                Layout.fillWidth: true
                font.pixelSize: 13
            }
            AppCheckBox {
                id: cbCatalog
                objectName: "clearDataCatalog"
                text: dialog.strings.clear_data_catalog || ""
                Layout.fillWidth: true
                font.pixelSize: 13
            }
            AppCheckBox {
                id: cbQueue
                objectName: "clearDataQueue"
                text: dialog.strings.clear_data_queue || ""
                Layout.fillWidth: true
                font.pixelSize: 13
            }
            AppCheckBox {
                id: cbSidecars
                objectName: "clearDataSidecars"
                text: dialog.strings.clear_data_sidecars || ""
                Layout.fillWidth: true
                font.pixelSize: 13
            }
            AppCheckBox {
                id: cbRecovery
                objectName: "clearDataRecovery"
                text: dialog.strings.clear_data_recovery || ""
                Layout.fillWidth: true
                font.pixelSize: 13
            }
        }

        Label {
            visible: !dialog.anyChecked
            Layout.fillWidth: true
            text: dialog.strings.clear_data_none || ""
            font.pixelSize: 12
            color: dialog.appRoot ? dialog.appRoot.theme.textMuted : "#6b7280"
            wrapMode: Text.Wrap
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 4
            spacing: 8
            Item { Layout.fillWidth: true }
            AppButton {
                objectName: "clearDataCancelButton"
                text: dialog.strings.confirm_cancel || ""
                variant: "secondary"
                onClicked: dialog.close()
            }
            AppButton {
                objectName: "clearDataConfirmButton"
                text: dialog.strings.clear_data_confirm || ""
                variant: "danger"
                enabled: dialog.anyChecked
                icon.source: dialog.appRoot
                             ? dialog.appRoot.iconPath("trash") : ""
                icon.width: 15
                icon.height: 15
                display: AbstractButton.TextBesideIcon
                onClicked: {
                    bridge.clearLocalData(cbLogs.checked, cbThumbs.checked,
                                          cbCatalog.checked, cbQueue.checked,
                                          cbSidecars.checked, cbRecovery.checked)
                    dialog.close()
                }
            }
        }
    }
}
