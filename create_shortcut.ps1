$ws = New-Object -ComObject WScript.Shell
$desktop = [System.Environment]::GetFolderPath('Desktop')
$lnk = $ws.CreateShortcut("$desktop\ITAD Facility Dashboard.lnk")
$lnk.TargetPath = 'C:\Users\Mark.Vaughan.INTELECA\AppData\Local\Programs\Python\Python312\pythonw.exe'
$lnk.Arguments = '"C:\Users\Mark.Vaughan.INTELECA\Documents\GitHub\ITAD_Facility_Dashboard\launcher.pyw"'
$lnk.WorkingDirectory = 'C:\Users\Mark.Vaughan.INTELECA\Documents\GitHub\ITAD_Facility_Dashboard'
$lnk.IconLocation = 'C:\Users\Mark.Vaughan.INTELECA\Documents\GitHub\ITAD_Facility_Dashboard\static\dashboard.ico'
$lnk.Description = 'ITAD Facility Health Dashboard'
$lnk.Save()
Write-Host 'Shortcut created on desktop'
