#define AppName "Asterion"
#define AppVersion "0.3.0"
#define AppPublisher "Asterion Project"
#define AppExeName "asterion.exe"

[Setup]
AppId={{8C3D67B4-0E5F-4E7E-9F0B-5F3B8F6A2D91}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\Asterion
DefaultGroupName=Asterion
UninstallDisplayName=Asterion
OutputDir=Output
OutputBaseFilename=Asterion-Setup-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
DisableProgramGroupPage=yes
Uninstallable=yes
CloseApplications=yes
RestartApplications=no
SetupLogging=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked
Name: "installwsl"; Description: "Install WSL 2 and Ubuntu (required for experimental iOS boot)"; GroupDescription: "Dependencies:"; Flags: checkedonce

[Files]
Source: "..\target\release\asterion.exe"; DestDir: "{app}"; DestName: "asterion.exe"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\assets\asterion-mark.svg"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "Configure-WSL.ps1"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Icons]
Name: "{group}\Asterion"; Filename: "{app}\asterion.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Asterion"; Filename: "{app}\asterion.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{sys}\wsl.exe"; Parameters: "--install --distribution Ubuntu"; Description: "Install WSL 2 and Ubuntu"; Tasks: installwsl; Flags: postinstall waituntilterminated
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{tmp}\Configure-WSL.ps1"""; Description: "Configure WSL 2 resources for Asterion"; Tasks: installwsl; Flags: postinstall runhidden waituntilterminated
Filename: "{tmp}\vc_redist.x64.exe"; Parameters: "/install /quiet /norestart"; StatusMsg: "Installing Microsoft Visual C++ runtime..."; Flags: runhidden waituntilterminated; Check: not IsVCRedistInstalled
Filename: "{app}\asterion.exe"; Description: "Launch Asterion"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
function IsVCRedistInstalled: Boolean;
var
  Installed: Cardinal;
begin
  Result := RegQueryDWordValue(HKLM64,
    'SOFTWARE\\Microsoft\\VisualStudio\\14.0\\VC\\Runtimes\\x64',
    'Installed', Installed) and (Installed = 1);
end;
