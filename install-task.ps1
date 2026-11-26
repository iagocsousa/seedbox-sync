# Registra o Seedbox Sync como tarefa agendada no Windows.
# Execute uma vez como Administrador (ou com seu usuário normal — ver abaixo).
#
# Uso:
#   .\install-task.ps1          # instala / atualiza a tarefa
#   .\install-task.ps1 -Remove  # remove a tarefa

param([switch]$Remove)

$TaskName  = "SeedboxSync"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$Python    = Join-Path $ScriptDir ".venv\Scripts\pythonw.exe"
$Script    = Join-Path $ScriptDir "server.py"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Tarefa '$TaskName' removida."
    exit 0
}

if (-not (Test-Path $Python)) {
    Write-Error "pythonw.exe não encontrado em $Python. Crie o venv e instale as dependências primeiro."
    exit 1
}
if (-not (Test-Path $Script)) {
    Write-Error "server.py não encontrado em $Script."
    exit 1
}

$Action  = New-ScheduledTaskAction `
    -Execute $Python `
    -Argument "`"$Script`"" `
    -WorkingDirectory $ScriptDir

# Dispara ao fazer login; reinicia automaticamente até 3x se travar.
$Trigger  = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit (New-TimeSpan -Hours 0) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 2) `
    -MultipleInstances IgnoreNew

# Roda com o usuário atual (sem precisar de senha nem de Admin).
$Principal = New-ScheduledTaskPrincipal `
    -UserId $env:USERNAME `
    -LogonType Interactive `
    -RunLevel Limited

$Task = New-ScheduledTask `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Sincroniza torrents concluídos com a seedbox Ultra.cc."

Register-ScheduledTask -TaskName $TaskName -InputObject $Task -Force | Out-Null

Write-Host ""
Write-Host "Tarefa '$TaskName' registrada com sucesso."
Write-Host "  Inicia automaticamente no proximo login."
Write-Host ""
Write-Host "Comandos uteis:"
Write-Host "  Iniciar agora  : Start-ScheduledTask  -TaskName $TaskName"
Write-Host "  Parar          : Stop-ScheduledTask   -TaskName $TaskName"
Write-Host "  Ver status     : Get-ScheduledTask    -TaskName $TaskName | Select-Object TaskName,State"
Write-Host "  Remover        : .\install-task.ps1 -Remove"
Write-Host ""
Write-Host "Logs em: $ScriptDir\logs\sync.log"
