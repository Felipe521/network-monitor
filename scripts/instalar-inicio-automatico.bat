@echo off
chcp 65001 >nul
setlocal EnableExtensions
rem Faz o Network Monitor iniciar sozinho quando você entra na sua conta do Windows.
rem
rem Cria um atalho na pasta Inicializar do seu usuário (não pede senha de administrador):
rem   %APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Network Monitor.lnk
rem O monitor passa a rodar em segundo plano, sem janela e sem abrir o navegador.
rem Para ver a interface, acesse http://127.0.0.1:8765. Para desfazer: remover-inicio-automatico.bat
cd /d "%~dp0.."
set "ROOT=%CD%"

call "%~dp0encontrar-python.bat"
if not defined PY goto :sem_python
for %%I in ("%PY%") do set "PYW=%%~dpIpythonw.exe"
if not exist "%PYW%" goto :sem_pythonw

set "LINK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Network Monitor.lnk"
rem Os caminhos seguem para o PowerShell como variáveis de ambiente, nunca dentro do comando.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK); $s.TargetPath = $env:PYW; $s.Arguments = '-m netmon --no-browser'; $s.WorkingDirectory = $env:ROOT; $s.Description = 'Network Monitor'; $s.Save()"
if errorlevel 1 goto :falhou

start "" "%PYW%" -m netmon --no-browser
echo Pronto: o Network Monitor inicia sozinho a cada login e já está rodando em segundo plano.
echo Interface: http://127.0.0.1:8765
echo Para desfazer: scripts\remover-inicio-automatico.bat
pause
exit /b 0

:sem_python
echo Python 3.9 ou mais novo não encontrado. Abra antes o "Iniciar Network Monitor.bat".
pause
exit /b 1

:sem_pythonw
echo Não encontrei o pythonw.exe ao lado do Python em uso:
echo %PY%
echo Ele vem com o instalador do python.org; reinstale o Python por lá e rode este arquivo de novo.
pause
exit /b 1

:falhou
echo Não foi possível criar o atalho de inicialização.
pause
exit /b 1
