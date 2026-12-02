@echo off
setlocal EnableExtensions

rem The launcher runs from Microsoft-Windows-Deployment/RunSynchronous during
rem specialize, as SYSTEM.  It deliberately returns success after writing a
rem diagnostic: a failed bootstrap must not make Windows Setup abort.
set "LOG=%WINDIR%\Temp\pvepack-specialize.log"
set "ROOT=C:\ProgramData\pvepack"
set "TASK=pvepack-bootstrap-system"
set "CDROOT=%~d0"

echo [%DATE% %TIME%] Starting specialize launcher.>>"%LOG%"
if not exist "%CDROOT%\bootstrap-system.ps1" (
  echo [%DATE% %TIME%] Bootstrap missing on %CDROOT%.>>"%LOG%"
  exit /b 0
)

mkdir "%ROOT%" 2>nul
for %%N in (bootstrap-system.ps1 sysprep-unattend.xml cloudbase-init.conf cloudbase-init-unattend.conf) do (
  copy /y "%CDROOT%\%%N" "%ROOT%\%%N" >>"%LOG%" 2>&1
  if errorlevel 1 (
    echo [%DATE% %TIME%] Failed to stage %%N.>>"%LOG%"
    exit /b 0
  )
)
rem Stage the pinned cloudbase-init MSI by wildcard: its filename comes from the
rem catalog/software pin, so a version bump needs no edit here.
copy /y "%CDROOT%\*.msi" "%ROOT%" >>"%LOG%" 2>&1
if errorlevel 1 (
  echo [%DATE% %TIME%] Failed to stage the cloudbase-init MSI.>>"%LOG%"
  exit /b 0
)

rem A SYSTEM /SC ONLOGON task cannot rely on an interactive SYSTEM logon.
rem Run every minute instead: the first attempt may precede networking, and
rem bootstrap-system.ps1 deletes this task only after it has enabled WinRM.
schtasks.exe /Create /TN "%TASK%" /SC MINUTE /MO 1 /RU SYSTEM /RL HIGHEST /TR "powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\ProgramData\pvepack\bootstrap-system.ps1" /F >>"%LOG%" 2>&1
if errorlevel 1 (
  echo [%DATE% %TIME%] Failed to register scheduled bootstrap task.>>"%LOG%"
  exit /b 0
)

rem Start once now. If networking is not ready during specialize, the minute
rem trigger retries in the SYSTEM context until the bootstrap succeeds.
schtasks.exe /Run /TN "%TASK%" >>"%LOG%" 2>&1
echo [%DATE% %TIME%] Scheduled bootstrap task %TASK%.>>"%LOG%"
exit /b 0
