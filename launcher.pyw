import subprocess, sys, os, time, webbrowser

PORT = 5052
script_dir = os.path.dirname(os.path.abspath(__file__))
pythonw = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')

# Kill anything on the port
subprocess.run(
    ['powershell', '-Command',
     f'$p=Get-NetTCPConnection -LocalPort {PORT} -EA SilentlyContinue;'
     f'if($p){{Stop-Process -Id $p.OwningProcess -Force -EA SilentlyContinue}}'],
    creationflags=subprocess.CREATE_NO_WINDOW, timeout=8
)

# Start Flask
subprocess.Popen(
    [pythonw, os.path.join(script_dir, 'app.py')],
    cwd=script_dir,
    creationflags=subprocess.CREATE_NO_WINDOW
)

time.sleep(3)
webbrowser.open(f'http://localhost:{PORT}')
