#define AppName "Downimg Suite"
#define AppVersion GetEnv("APP_VERSION")
#define AppPublisher "Downimg Suite"

[Setup]
AppId={{7D59D6B7-3F1E-49C4-93E4-DA3A4B5E1101}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\Downimg Suite
UsePreviousAppDir=yes
DefaultGroupName={#AppName}
OutputDir=..\dist\installer
OutputBaseFilename=DownimgSuite-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
UninstallDisplayIcon={app}\DownimgSuite.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
; Reuse the existing installation directory. User downloads/configuration are kept outside {app}.
; The same AppId makes this an upgrade of the existing Downimg Suite installation.
Source: "..\dist\DownimgSuite\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\dist\updater\DownimgUpdater.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Downimg Suite"; Filename: "{app}\DownimgSuite.exe"; WorkingDir: "{app}"
Name: "{group}\Check for Downimg Suite updates"; Filename: "{app}\DownimgUpdater.exe"; Parameters: """{app}"""; WorkingDir: "{app}"
Name: "{autodesktop}\Downimg Suite"; Filename: "{app}\DownimgSuite.exe"; WorkingDir: "{app}"; Tasks: desktopicon

; Existing app data and downloads are not removed during an upgrade.
; One launcher opens both tools as tabs. No background service or auto-start.
