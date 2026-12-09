# Prompts for AI provider API keys without echoing them and saves them as
# user environment variables for edward on GEM12. AI2 reads them on the next
# request; no restart is needed. Press Enter to skip a key and keep it as is.
foreach ($name in 'DEEPSEEK_API_KEY', 'OPENROUTER_API_KEY') {
    $existing = [Environment]::GetEnvironmentVariable($name, 'User')
    $hint = if ($existing) { 'set; Enter keeps it' } else { 'not set; Enter skips' }
    $secure = Read-Host "$name ($hint)" -AsSecureString
    $value = [Net.NetworkCredential]::new('', $secure).Password.Trim()
    if ($value) {
        [Environment]::SetEnvironmentVariable($name, $value, 'User')
        Write-Host "$name saved." -ForegroundColor Green
    } else {
        Write-Host "$name unchanged."
    }
    Remove-Variable value, secure
}
