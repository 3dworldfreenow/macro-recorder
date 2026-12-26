# A window whose number changes every 20 ms (so the screen keeps changing)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$f = New-Object Windows.Forms.Form
$f.Text = "Ticker"; $f.Width = 360; $f.Height = 160; $f.TopMost = $true
$f.StartPosition = "Manual"; $f.Left = 20; $f.Top = 20
$l = New-Object Windows.Forms.Label
$l.Font = New-Object Drawing.Font("Segoe UI", 36); $l.AutoSize = $true
$f.Controls.Add($l)
$t = New-Object Windows.Forms.Timer; $t.Interval = 20
$script:n = 0
$t.Add_Tick({ $script:n++; $l.Text = "$script:n" })
$t.Start()
[void]$f.ShowDialog()
