#requires -Version 5.1
#requires -RunAsAdministrator
param([string]$Root = (Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'PC-Hotspot'))
$ErrorActionPreference = 'Stop'

# ProgramData permits non-admin folder creation. Attach the ACL at creation,
# then reject an existing path unless it already meets the same requirements.
function Initialize-PrivateDirectory([string]$Path) {
    $security = [Security.AccessControl.DirectorySecurity]::new()
    $security.SetSecurityDescriptorSddlForm('O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)')
    $folder = [IO.Directory]::CreateDirectory($Path, $security)
    if ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Unexpected directory link: $Path"
    }
    $acl = $folder.GetAccessControl()
    $sid = [Security.Principal.SecurityIdentifier]
    $trusted = @('S-1-5-18', 'S-1-5-32-544')
    $rules = $acl.GetAccessRules($true, $true, $sid)
    if (!$acl.AreAccessRulesProtected -or $acl.GetOwner($sid).Value -notin $trusted -or $rules.Count -ne 2) {
        throw "Refusing an untrusted directory: $Path"
    }
    foreach ($id in $trusted) {
        $ok = $rules | Where-Object {
            $_.IdentityReference.Value -eq $id -and $_.FileSystemRights -eq 'FullControl' -and
            $_.AccessControlType -eq 'Allow' -and [int]$_.InheritanceFlags -eq 3 -and
            $_.PropagationFlags -eq 'None'
        }
        if (!$ok) { throw "Invalid permissions: $Path" }
    }
}

if ([IO.Path]::GetFullPath($Root) -ne (Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'PC-Hotspot')) {
    throw 'Use the PC-Hotspot folder in ProgramData.'
}
Initialize-PrivateDirectory $Root
. "$PSScriptRoot\state.ps1"
Write-HotspotJson (Join-Path $Root 'adapters.json') @(Get-WifiDirectIndexes)
