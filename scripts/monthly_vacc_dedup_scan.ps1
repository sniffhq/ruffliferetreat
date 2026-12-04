# monthly_vacc_dedup_scan.ps1
# ─────────────────────────────────────────────────────────────────────────────
# Calls the vaccination duplicate scan endpoint on the 1st of each month.
# Set up in Windows Task Scheduler to run monthly (1st of month, 8:05 AM).
#
# Task Scheduler settings:
#   Program:   powershell.exe
#   Arguments: -ExecutionPolicy Bypass -File "C:\RuffLifeRetreat\scripts\monthly_vacc_dedup_scan.ps1"
#   Trigger:   Monthly — Day 1, 8:05 AM
# ─────────────────────────────────────────────────────────────────────────────

$Url    = "https://rufflife.app/admin/settings/vacc-duplicates/scan"
$Secret = "YOUR_REMINDER_SECRET_HERE"   # must match REMINDER_SECRET in .env

$headers = @{ "X-Reminder-Secret" = $Secret }

try {
    $response = Invoke-WebRequest -Uri $Url -Method POST -Headers $headers -UseBasicParsing
    $body = $response.Content | ConvertFrom-Json

    if ($body.ok) {
        if ($body.duplicates -gt 0) {
            Write-Output "$(Get-Date) — Duplicate scan: $($body.duplicates) duplicate(s) across $($body.pets_affected) pet(s). Staff SMS sent."
        } else {
            Write-Output "$(Get-Date) — Duplicate scan: No duplicates found."
        }
    } else {
        Write-Output "$(Get-Date) — Duplicate scan returned error: $($body.error)"
    }
} catch {
    Write-Output "$(Get-Date) — Duplicate scan failed: $_"
}
