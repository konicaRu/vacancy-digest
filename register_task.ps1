# Регистрирует задачу в Планировщике Windows:
#   один выпуск в день — через 10 минут после входа в систему (успевает подключиться Browsec VPN).
#   Вечерний запуск в 17:00 убран 07.12 по просьбе пользователя: всё новое собирает утренний выпуск.
#   Выпуск не чаще раза: повторный вход письма не шлёт (это проверяет сам скрипт).
#   Самопроверка (04.12): после каждого старта задача повторяется каждые 20 минут в течение 3 часов. Выпуск уже
#   ушёл, отложен кнопкой окна или пропущен — повтор сразу выходит; не ушёл (сбой, сон) — новая попытка;
#   после 3 неудачных — письмо с причинами. 3 часа — чтобы «Отложить на 1 час» успевало сработать.
#   Без консоли: pythonw.exe + окно хода выпуска (vd/monitor.py); журнал — logs/run.log.
# Запуск: правый клик → «Выполнить с помощью PowerShell»
#   или: powershell -ExecutionPolicy Bypass -File register_task.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$taskName = "VacancyDigest"

$pythonw  = Join-Path $root ".venv\Scripts\pythonw.exe"
$action   = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$(Join-Path $root 'main.py')`"" -WorkingDirectory $root
$logon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$logon.Delay = "PT10M"
$retry = (New-ScheduledTaskTrigger -Once -At "00:00" -RepetitionInterval (New-TimeSpan -Minutes 20) `
    -RepetitionDuration (New-TimeSpan -Hours 3 -Minutes 1)).Repetition
$logon.Repetition = $retry
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($logon) -Settings $settings `
    -Description "Дайджест вакансий (утро): Telegram, карьерные сайты, LinkedIn -> письмо" -Force | Out-Null

Write-Host "Задача '$taskName' зарегистрирована: через 10 минут после входа в Windows (один выпуск в день),"
Write-Host "с повтором каждые 20 минут в течение 3 часов (до 3 попыток выпуска, письмо о сбое, «Отложить на 1 час»)."
Write-Host "Проверить вручную: Start-ScheduledTask -TaskName $taskName"
