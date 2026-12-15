@echo off
chcp 65001 >nul
echo Adding Windows Firewall rule for TCP port 8000...
netsh advfirewall firewall add rule name="PMCS Material Control 8000" dir=in action=allow protocol=TCP localport=8000
echo Done! LAN users can now access http://YOUR_IP:8000
pause
