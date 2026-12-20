# Run through the optional LAN access button in Codex Network.
# The script never changes the network profile.
#Requires -RunAsAdministrator
$ErrorActionPreference = 'Stop'
$agentRules = @(
    @{ Name = 'CodexNetwork-Discovery'; Label = 'Codex Network discovery'; Protocol = 'UDP'; Port = 45843 },
    @{ Name = 'CodexNetwork-Tasks'; Label = 'Codex Network connections'; Protocol = 'TCP'; Port = 45840 }
)
try {
    foreach ($agentRule in $agentRules) {
        if (-not (Get-NetFirewallRule -Name $agentRule.Name -ErrorAction SilentlyContinue)) {
            New-NetFirewallRule -Name $agentRule.Name -DisplayName $agentRule.Label -Direction Inbound `
                -Action Allow -Protocol $agentRule.Protocol -LocalPort $agentRule.Port `
                -RemoteAddress LocalSubnet4 -Profile Private | Out-Null
        }
    }
    Write-Host 'Codex Network is enabled for local devices on Private network profiles.'
} catch {
    Write-Host $_ -ForegroundColor Red
    Read-Host 'Press Enter to close this window'
    exit 1
}
