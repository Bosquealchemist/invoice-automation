# Daily invoice run (called by the Claude scheduled task, or by hand).
# Downloads new invoices from the 4 dropshippers + Gmail, matches TEMU POs,
# and writes data\sheet_queue.json for the Google Sheet.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
$log = Join-Path $PSScriptRoot ("logs\daily_{0:yyyyMMdd_HHmm}.log" -f (Get-Date))
& "$PSScriptRoot\.venv\Scripts\python.exe" -m invoice_app run *>&1 | Tee-Object -FilePath $log
