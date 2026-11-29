; Inno Setup script for JarvisSetup.exe. Build with packaging\build.ps1.
; Installs for the current user only (no admin prompt), into
; %LOCALAPPDATA%\Programs\Jarvis. Settings and memory live in %APPDATA%\Jarvis
; and survive updates and uninstalls.

#define AppName "Jarvis"
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6F1B7C2E-3D4A-4E8B-9C21-7A5D0E9F4B13}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Jarvis
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=output
OutputBaseFilename=JarvisSetup
SetupIconFile=..\jarvis.ico
UninstallDisplayIcon={app}\Jarvis.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Put Jarvis on the desktop"; GroupDescription: "Shortcuts:"
Name: "startup"; Description: "Start Jarvis when I sign in to Windows"; GroupDescription: "Shortcuts:"

[Files]
Source: "dist\Jarvis\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\Jarvis.exe"; AppUserModelID: "Jarvis.VoiceAssistant"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Jarvis.exe"; AppUserModelID: "Jarvis.VoiceAssistant"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\Jarvis.exe"; AppUserModelID: "Jarvis.VoiceAssistant"; Tasks: startup

[Run]
Filename: "{app}\Jarvis.exe"; Description: "Start Jarvis now"; Flags: nowait postinstall skipifsilent
; Silent installs are his own updates: start him again afterwards.
Filename: "{app}\Jarvis.exe"; Flags: nowait runasoriginaluser; Check: WizardSilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/c taskkill /im Jarvis.exe /f"; Flags: runhidden; RunOnceId: "StopJarvis"
