; Inno Setup 6 Script for PDF Document Manager v1.4.30 (Windows Offline)
; Build requires Inno Setup 6 (ISCC.exe) after running packaging\build_windows.ps1.
; User data in %LOCALAPPDATA%\PDF_Document_Manager and user source PDFs are NEVER removed on uninstall.

#define MyAppName "PDF Document Manager"
#define MyAppVersion "1.4.30"
#define MyAppPublisher "Nguyễn Hoàng Cường"
#define MyAppExeName "PDFDocumentManager.exe"
#define PortableSourceDir "..\release\PDF_Document_Manager_v1.4.30_Portable"

[Setup]
AppId={{8E2B41A7-62A1-4D88-9F14-3B2D4C901001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
OutputDir=..\release
OutputBaseFilename=PDF_Document_Manager_v{#MyAppVersion}_Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
UninstallDisplayIcon={app}\{#MyAppExeName}
ChangesAssociations=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "contextmenu"; Description: "Gắn vào menu chuột phải Windows Explorer (Rà soát & Đổi tên PDF nhanh)"; GroupDescription: "Tích hợp Windows Explorer:"
Name: "autostart"; Description: "Tự khởi động cùng Windows (chạy ngầm dưới khay hệ thống)"; GroupDescription: "Tích hợp Windows Explorer:"

[Files]
; Exclude portable.flag so installed version stores DB/logs in %LOCALAPPDATA%\PDFDocumentManager
Source: "{#PortableSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "portable.flag,portable_data\*"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Gỡ cài đặt {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; Per-user HKCU Windows Explorer right-click integration (zero Admin, auto-cleaned on uninstall)
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.pdf\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: ""; ValueData: "PDF Document Manager — Trích xuất lại && Đề xuất đổi tên..."; Flags: uninsdeletekey; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.pdf\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: "MUIVerb"; ValueData: "PDF Document Manager — Trích xuất lại && Đề xuất đổi tên..."; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.pdf\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Document"; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.pdf\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\{#MyAppExeName}"",0"; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.pdf\shell\PDFDocManager_AdHocRename\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" --adhoc-rename ""%1"""; Tasks: contextmenu

Root: HKCU; Subkey: "Software\Classes\Directory\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: ""; ValueData: "PDF Document Manager — Rà soát && Đổi tên PDF trong thư mục..."; Flags: uninsdeletekey; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\Directory\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: "MUIVerb"; ValueData: "PDF Document Manager — Rà soát && Đổi tên PDF trong thư mục..."; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\Directory\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Document"; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\Directory\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\{#MyAppExeName}"",0"; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\Directory\shell\PDFDocManager_AdHocRename\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" --adhoc-rename ""%1"""; Tasks: contextmenu

Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: ""; ValueData: "PDF Document Manager — Rà soát && Đổi tên PDF tại đây..."; Flags: uninsdeletekey; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: "MUIVerb"; ValueData: "PDF Document Manager — Rà soát && Đổi tên PDF tại đây..."; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\PDFDocManager_AdHocRename"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\{#MyAppExeName}"",0"; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\PDFDocManager_AdHocRename\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" --adhoc-rename ""%V"""; Tasks: contextmenu

; Per-user HKCU Windows auto-start (minimized to tray, auto-cleaned on uninstall)
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "PDFDocumentManager"; ValueData: """{app}\{#MyAppExeName}"" --start-minimized"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
