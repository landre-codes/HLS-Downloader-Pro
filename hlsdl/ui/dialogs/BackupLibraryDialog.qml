import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../components"

// Biblioteca de originais arquivados em HLS-Backups. Permite abrir a pasta,
// listar os backups e restaurar um original sem sobrescrever arquivos atuais.
Dialog {
    id: dialog

    property var appRoot: null
    property var strings: ({})
    property var backend: null

    parent: appRoot ? appRoot.contentItem : null
    modal: true
    width: appRoot ? Math.min(860, appRoot.width - 40) : 820
    height: appRoot ? Math.min(620, appRoot.height - 40) : 560
    x: appRoot ? (appRoot.width - width) / 2 : 0
    y: appRoot ? (appRoot.height - height) / 2 : 0
    padding: 0
    standardButtons: Dialog.NoButton
    closePolicy: Popup.CloseOnEscape
    objectName: "backupLibraryDialog"

    onOpened: if (backend)
                  backend.refreshBackupLibrary()

    contentItem: AppDialogSurface {
        id: surface
        objectName: "backupLibrarySurface"
        theme: dialog.appRoot ? dialog.appRoot.theme : null
        dialog: dialog
        appRoot: dialog.appRoot
        strings: dialog.strings
        title: dialog.strings.backup_library_title || ""
        subtitle: dialog.strings.backup_library_subtitle || ""
        iconSource: dialog.appRoot ? dialog.appRoot.iconPath("package") : ""
        showCloseButton: true
        closeText: dialog.strings.dlg_error_close || ""
        resizable: true
        minDialogWidth: 560
        minDialogHeight: 380
        width: dialog.width
        height: dialog.height
        implicitWidth: dialog.width
        implicitHeight: dialog.height
        contentSpacing: 8

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Label {
                Layout.fillWidth: true
                text: dialog.backend ? dialog.backend.backupLibraryPath : ""
                elide: Text.ElideMiddle
                font.pixelSize: 11
                color: dialog.appRoot ? dialog.appRoot.theme.textSecondary : "#4f5862"
            }
            AppButton {
                text: dialog.strings.btn_open || ""
                variant: "secondary"
                size: "compact"
                icon.source: dialog.appRoot ? dialog.appRoot.iconPath("open") : ""
                icon.width: 15
                icon.height: 15
                display: AbstractButton.TextBesideIcon
                onClicked: dialog.backend.openBackupLibrary()
            }
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 220
            radius: 8
            color: dialog.appRoot ? dialog.appRoot.theme.tableBg : "#f5f8fd"
            border.width: 1
            border.color: dialog.appRoot ? dialog.appRoot.theme.cardBorder : "#d8e1ee"
            clip: true

            ListView {
                id: backupList
                objectName: "backupLibraryList"
                anchors.fill: parent
                anchors.margins: 6
                clip: true
                model: dialog.backend
                       ? dialog.backend.backupLibraryItems : []
                spacing: 0
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar {}

                delegate: Item {
                    width: backupList.width
                    height: 58

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 8
                        anchors.rightMargin: 8
                        spacing: 10

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 1
                            Label {
                                Layout.fillWidth: true
                                text: modelData.name
                                elide: Text.ElideMiddle
                                font.pixelSize: 13
                                font.bold: true
                                color: dialog.appRoot ? dialog.appRoot.theme.text : "#1f2937"
                            }
                            Label {
                                Layout.fillWidth: true
                                text: modelData.original
                                elide: Text.ElideMiddle
                                font.pixelSize: 10
                                color: dialog.appRoot
                                       ? dialog.appRoot.theme.textSecondary : "#4f5862"
                            }
                        }
                        Label {
                            text: modelData.size > 0
                                  ? dialog.appRoot.formatBytes(modelData.size) : "\u2014"
                            font.pixelSize: 11
                            color: dialog.appRoot
                                   ? dialog.appRoot.theme.textSecondary : "#4f5862"
                        }
                        AppButton {
                            text: dialog.strings.win_restore || ""
                            variant: "secondary"
                            size: "compact"
                            icon.source: dialog.appRoot
                                         ? dialog.appRoot.iconPath("retry") : ""
                            icon.width: 14
                            icon.height: 14
                            display: AbstractButton.TextBesideIcon
                            onClicked: dialog.backend.restoreBackup(modelData.backup)
                        }
                    }
                    Rectangle {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        height: 1
                        color: dialog.appRoot ? dialog.appRoot.theme.divider : "#d8e1ee"
                    }
                }
            }

            Label {
                anchors.centerIn: parent
                width: parent.width - 32
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                visible: !dialog.backend
                         || dialog.backend.backupLibraryItems.length === 0
                text: dialog.strings.backup_library_empty || ""
                font.pixelSize: 12
                color: dialog.appRoot
                       ? dialog.appRoot.theme.textSecondary : "#4f5862"
            }
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 2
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
