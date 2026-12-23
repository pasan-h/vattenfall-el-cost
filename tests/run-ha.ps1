# Run from Windows with either local Docker or a trusted SSH host running Docker.
param([string]$DockerHost)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    $payload = @'
import zipfile,io,base64,pathlib
b=io.BytesIO()
with zipfile.ZipFile(b,'w',zipfile.ZIP_DEFLATED) as z:
    for p in [*pathlib.Path('custom_components').rglob('*'), pathlib.Path('tests/ha_check.py')]:
        if p.suffix in ('.py','.json','.png'):
            z.write(p)
print(base64.b64encode(b.getvalue()).decode())
'@ | python -
    if ($LASTEXITCODE) { throw 'Packaging failed' }
    $options = @('run','--rm','--network','none','--memory','1g','--cpus','1',
                 '--cap-drop','ALL','--security-opt','no-new-privileges',
                 '--tmpfs','/config:rw,size=128m','--entrypoint','python','-i',
                 'ghcr.io/home-assistant/home-assistant:2026.12.3','-u','-c')
    $bootstrap = 'import base64,sys,zipfile,io,os,runpy;os.chdir(sys.argv[1]);zipfile.ZipFile(io.BytesIO(base64.b64decode(sys.stdin.buffer.read()))).extractall();sys.path.insert(0,sys.argv[1]);runpy.run_path(sys.argv[2])'
    if ($DockerHost) {
        $command = "docker $($options -join ' ') '$bootstrap' /config tests/ha_check.py"
        $payload | C:\Windows\System32\OpenSSH\ssh.exe -o BatchMode=yes -- $DockerHost $command
    } else {
        $payload | docker @options $bootstrap /config tests/ha_check.py
    }
    if ($LASTEXITCODE) { throw 'Home Assistant test failed' }
} finally {
    Pop-Location
}
