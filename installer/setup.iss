#define MyAppName "PEREKUP AI PRO"
[Setup]
AppId=PerekupAIPro
AppName={#MyAppName}
AppVersion=0.3.0
AppComments=Инженерная сборка. Не прошла продуктовую приёмку.
DefaultDirName={localappdata}\Programs\PerekupAIPro
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\release
OutputBaseFilename=PEREKUP-AI-PRO-Engineering-Setup
Compression=lzma2
SolidCompression=yes
DiskSpanning=yes
DiskSliceSize=2000000000
UninstallDisplayIcon={app}\PerekupAI.exe
CloseApplications=yes
[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
[Tasks]
Name: "autostart"; Description: "Запускать приложение после входа в Windows"; Flags: unchecked
[Files]
Source: "..\dist\PerekupAI\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\release\THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\release\build-manifest.json"; DestDir: "{app}"; Flags: ignoreversion
[Icons]
Name: "{group}\PEREKUP AI PRO"; Filename: "{app}\PerekupAI.exe"
Name: "{userstartup}\PEREKUP AI PRO"; Filename: "{app}\PerekupAI.exe"; Tasks: autostart
[Run]
Filename: "{app}\PerekupAI.exe"; Description: "Запустить PEREKUP AI PRO"; Flags: nowait postinstall skipifsilent
