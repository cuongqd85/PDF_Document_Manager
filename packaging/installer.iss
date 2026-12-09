; Inno Setup 6 Script for PDF Document Manager v1.4.22 (Windows Offline)
; Build requires Inno Setup 6 (ISCC.exe) after running packaging\build_windows.ps1.
; User data in %LOCALAPPDATA%\PDF_Document_Manager and user source PDFs are NEVER removed on uninstall.

#define MyAppName "PDF Document Manager"
#define MyAppVersion "1.4.22"
#define MyAppPublisher "Nguyễn Hoàng Cường"
#define MyAppExeName "PDFDocumentManager.exe"
#define PortableSourceDir "..\release\PDF_Document_Manager_v1.4.22_Portable"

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

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Exclude portable.flag so installed version stores DB/logs in %LOCALAPPDATA%\PDFDocumentManager
Source: "{#PortableSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "portable.flag,portable_data\*"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Gỡ cài đặt {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
