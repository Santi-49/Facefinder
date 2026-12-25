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
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\src\facefinder\static\facefinder.ico
UninstallDisplayIcon={app}\Facefinder.exe
OutputDir=..\dist
OutputBaseFilename=Facefinder-Setup-{#Version}
Compression=lzma2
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
Name: "{autoprograms}\Facefinder"; Filename: "{app}\Facefinder.exe"
Name: "{autodesktop}\Facefinder"; Filename: "{app}\Facefinder.exe"

[Run]
Filename: "{app}\Facefinder.exe"; Description: "Abrir Facefinder"; Flags: nowait postinstall
