; Makes Facefinder-Setup.exe with Inno Setup, from what build_exe.bat leaves in dist.
; The names, the faces and the settings are in {app}\data: neither updating nor uninstalling
; touches them.
#ifndef Version
  #define Version "0.0.0"
#endif

[Setup]
AppId=Facefinder
AppName=Facefinder
AppVersion={#Version}
DefaultDirName={localappdata}\Programs\Facefinder
DisableDirPage=auto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
; Two at once would delete what the other one is writing. The second one goes away
SetupMutex=Facefinder-Setup
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\src\facefinder\static\facefinder.ico
UninstallDisplayIcon={app}\Facefinder.exe
OutputDir=..\dist
OutputBaseFilename=Facefinder-Setup-{#Version}
Compression=lzma2/ultra64
LZMADictionarySize=131072
LZMAUseSeparateProcess=yes
SolidCompression=yes
WizardStyle=modern
WizardImageFile=installer-side.bmp
WizardSmallImageFile=installer-corner.bmp

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Facefinder\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Facefinder"; Filename: "{app}\Facefinder.exe"; AppUserModelID: "nicegui.Facefinder"
Name: "{autodesktop}\Facefinder"; Filename: "{app}\Facefinder.exe"; AppUserModelID: "nicegui.Facefinder"

[Registry]
; Whether it opens with the computer is chosen in the program: see startup.py
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "Facefinder"; ValueType: none; Flags: uninsdeletevalue dontcreatekey
; What the notices need is written by the program: see toast.py
Root: HKCU; Subkey: "Software\Classes\facefinder"; ValueType: none; Flags: uninsdeletekey dontcreatekey
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\Facefinder"; ValueType: none; Flags: uninsdeletekey dontcreatekey

[Run]
Filename: "{app}\Facefinder.exe"; Parameters: "{param:OPENS|app}"; Description: "Abrir Facefinder"; Flags: nowait postinstall

[Code]
// Closes the program before anything is touched, also when it is only next to the clock: a file
// in use would leave it half installed. taskkill returns 128 when there is none left
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Left, Code: Integer;
begin
  for Left := 40 downto 1 do
  begin
    if not Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM Facefinder.exe', '', SW_HIDE,
                ewWaitUntilTerminated, Code) or (Code = 128) then
      Exit;
    Sleep(250);
  end;
  Result := 'No se ha podido cerrar Facefinder. Reinicia el ordenador y vuelve a abrir este instalador.';
end;
