#define MyAppName "PEREKUP AI PRO"
#ifndef MyAppId
  #define MyAppId "PerekupAIPro"
#endif
#ifndef MyAppVersion
  #define MyAppVersion "0.3.0"
#endif
#ifndef MyOutputBase
  #define MyOutputBase "PEREKUP-AI-PRO-Engineering-Setup"
#endif
[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppComments=Инженерная сборка. Не прошла продуктовую приёмку.
DefaultDirName={localappdata}\Programs\PerekupAIPro
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\release
OutputBaseFilename={#MyOutputBase}
Compression=lzma2
SolidCompression=yes
DiskSpanning=yes
DiskSliceSize=2000000000
UninstallDisplayIcon={app}\PerekupAI.exe
; Exact mutex name is created by perekup/lifecycle.py. Never terminate the app for updates.
AppMutex=Local\PerekupAIPro.App
SetupMutex=Local\{#MyAppId}.Setup
CloseApplications=no
RestartApplications=no
MinVersion=10.0
[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
[Tasks]
Name: "autostart"; Description: "Запускать приложение после входа в Windows"; Flags: unchecked
[Files]
Source: "..\dist\PerekupAI\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\release\THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\release\build-manifest.json"; DestDir: "{app}"; Flags: ignoreversion
#ifndef LifecycleTest
[Icons]
Name: "{group}\PEREKUP AI PRO"; Filename: "{app}\PerekupAI.exe"
Name: "{userstartup}\PEREKUP AI PRO"; Filename: "{app}\PerekupAI.exe"; Tasks: autostart
#endif
[Run]
Filename: "{app}\PerekupAI.exe"; Description: "Запустить PEREKUP AI PRO"; Flags: nowait postinstall skipifsilent

[Code]
function GetFileAttributesW(FileName: String): LongWord;
  external 'GetFileAttributesW@kernel32.dll stdcall';

function IsSameOrBelow(const Candidate, Parent: String): Boolean;
var
  NormalCandidate, NormalParent: String;
begin
  NormalCandidate := AddBackslash(ExpandFileName(Candidate));
  NormalParent := AddBackslash(ExpandFileName(Parent));
  Result := CompareText(Copy(NormalCandidate, 1, Length(NormalParent)), NormalParent) = 0;
end;

function HasReparseAncestor(Directory: String): Boolean;
var
  Attributes: LongWord;
  Parent: String;
begin
  Result := False;
  Directory := RemoveBackslashUnlessRoot(ExpandFileName(Directory));
  while Length(Directory) > 3 do begin
    Attributes := GetFileAttributesW(Directory);
    if (Attributes <> $FFFFFFFF) and ((Attributes and $400) <> 0) then begin
      Result := True;
      exit;
    end;
    Parent := ExtractFileDir(Directory);
    if CompareText(Parent, Directory) = 0 then exit;
    Directory := Parent;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Target, DataDirectory, EnvironmentData: String;
begin
  Result := '';
  Target := WizardDirValue;
  DataDirectory := ExpandConstant('{localappdata}\PerekupAI');
  EnvironmentData := GetEnv('LOCALAPPDATA');
  if IsSameOrBelow(Target, DataDirectory) or
     ((EnvironmentData <> '') and IsSameOrBelow(Target, AddBackslash(EnvironmentData) + 'PerekupAI')) or
     FileExists(AddBackslash(Target) + 'data.sqlite') then begin
    Result := 'Выберите отдельную папку программы. Установка в папку пользовательской базы запрещена.';
    exit;
  end;
  if HasReparseAncestor(Target) then
    Result := 'Выберите обычную папку без символических ссылок и точек соединения. Пользовательские данные не изменяются.';
end;
