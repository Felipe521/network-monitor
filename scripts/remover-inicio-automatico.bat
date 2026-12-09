@echo off
chcp 65001 >nul
setlocal EnableExtensions
rem Desfaz o início automático: encerra o monitor em segundo plano e apaga o atalho de inicialização.
rem O histórico (pasta data\) não é tocado.
cd /d "%~dp0.."

set "LINK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Network Monitor.lnk"
call "%~dp0encontrar-python.bat"
if defined PY "%PY%" -m netmon --stop

if exist "%LINK%" (
  del "%LINK%"
  echo Início automático removido.
) else (
  echo O início automático não estava instalado.
)
pause
