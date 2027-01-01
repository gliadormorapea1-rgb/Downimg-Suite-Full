#define AppName "Downimg Suite"
#define AppVersion "1.2.0"
#define AppPublisher "Downimg Suite"

[Setup]
AppId={{7D59D6B7-3F1E-49C4-93E4-DA3A4B5E1101}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\Downimg Suite
DefaultGroupName={#AppName}
OutputDir=..\dist\installer
OutputBaseFilename=DownimgSuite-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\DownimgSuite.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "..\dist\DownimgSuite\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Downimg Suite"; Filename: "{app}\DownimgSuite.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Downimg Suite"; Filename: "{app}\DownimgSuite.exe"; WorkingDir: "{app}"; Tasks: desktopicon

; One launcher opens both tools as tabs. No background service or auto-start.
