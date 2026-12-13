; =====================================================================
; Generic Inno Setup script for Muse-built Windows apps (REUSABLE).
;
; Per-user installer: NO admin rights needed to install, NO Python
; requirement. Installs one PyInstaller-built exe into
;   {localappdata}\Programs\<InstallFolder>
; creates a Start Menu shortcut (+ optional Desktop shortcut), and
; registers a standard uninstaller (Settings > Apps).
;
; Every per-app value is an Inno preprocessor define whose default
; below is THIS app's value, taken from packaging\app-config.json —
; a bare ISCC run therefore builds House Cameras, never some other
; app (Pack C F07: the template's original defaults named a
; different app entirely). The build script / CI passes /D defines
; read from packaging\app-config.json, e.g.:
;   ISCC /DMyAppName="Other App" /DMyExeName="Other.exe" setup.iss
; See TEMPLATE-NOTES.md before reusing: each app MUST get its own
; MyAppId GUID (that is the uninstall identity in Windows).
; =====================================================================

#ifndef MyAppId
  #define MyAppId "FCE5ED20-E8FB-4E8E-A321-74310CA2A958"
#endif
#ifndef MyAppName
  #define MyAppName "House Cameras"
#endif
#ifndef MyAppVersion
  #define MyAppVersion "1.0.1"
#endif
#ifndef MyAppPublisher
  #define MyAppPublisher "smartyourtv"
#endif
#ifndef MyExeName
  #define MyExeName "HouseCameras.exe"
#endif
#ifndef MyInstallFolder
  #define MyInstallFolder "HouseCameras"
#endif
#ifndef MySetupBaseName
  #define MySetupBaseName "HouseCameras-Setup"
#endif
; Path to the PyInstaller output. Default assumes this .iss lives in
; packaging\ and PyInstaller wrote to <repo root>\dist\.
#ifndef MySourceExe
  #define MySourceExe "..\dist\" + MyExeName
#endif
#ifndef MyOutputDir
  #define MyOutputDir "..\dist"
#endif

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; Per-user install: lowest privileges, no admin prompt to install.
PrivilegesRequired=lowest
; No privilege overrides: the OverridesAllowed directive is intentionally
; omitted. Inno Setup 6 accepts only "commandline" and/or "dialog" there;
; any other value (e.g. "no") fails compilation (caught in CI 2026-10-17).
DefaultDirName={localappdata}\Programs\{#MyInstallFolder}
; Single program, single shortcut set - skip the group-name page so
; the wizard stays Next / Install / Finish simple.
DisableProgramGroupPage=yes
DefaultGroupName={#MyAppName}
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyExeName}
OutputDir={#MyOutputDir}
OutputBaseFilename={#MySetupBaseName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Unsigned for now: Windows SmartScreen will warn on first run
; ("More info" -> "Run anyway"). Documented in the README.

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#MySourceExe}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyExeName}"; Description: "Launch {#MyAppName} now"; Flags: nowait postinstall skipifsilent

[Code]
// Pack C F11: silent installs are refused. This installer is for a
// person at the machine; /SILENT and /VERYSILENT would install with
// no human present and no chance to read anything. (Revisit only
// on an explicit HQ ruling recorded in the build record.)
function InitializeSetup(): Boolean;
begin
  Result := True;
  if WizardSilent() then
  begin
    MsgBox('This installer must be run normally, not silently. ' +
           'Double-click it and follow the steps.', mbError, MB_OK);
    Result := False;
  end;
end;
