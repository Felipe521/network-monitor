@echo off
chcp 65001 >nul
setlocal EnableExtensions
rem Network Monitor: dê dois cliques neste arquivo no Explorador de Arquivos para abrir o monitor.
rem
rem O que este arquivo faz: procura um Python 3.9 ou mais novo, inicia o monitor numa
rem janela própria (que cria o banco de dados local na primeira vez) e abre a interface
rem no navegador. Não instala nada e não pede senha de administrador.
rem Para encerrar: Ctrl+C na janela do monitor, ou feche essa janela.
title Network Monitor
cd /d "%~dp0"

if not exist "netmon\__main__.py" (
  echo.
  echo   Os arquivos do Network Monitor não estão ao lado deste iniciador.
  echo   Se você abriu o arquivo de dentro do ZIP baixado, extraia o ZIP antes:
  echo   botão direito no arquivo .zip, "Extrair tudo...", e abra o iniciador na pasta extraída.
  echo.
  pause
  exit /b 1
)

call "scripts\encontrar-python.bat"
if not defined PY goto :sem_python

rem Com argumentos (ex.: --version, --check, --port 9000), roda nesta mesma janela.
if not "%~1"=="" goto :com_argumentos

echo Network Monitor: iniciando com
"%PY%" --version
set "NETMON_HOLD=1"
start "Network Monitor" "%PY%" -m netmon
exit /b 0

:com_argumentos
"%PY%" -m netmon %*
exit /b %errorlevel%

:sem_python
echo.
echo   O Network Monitor precisa do Python 3.9 ou mais novo, e ele não foi encontrado.
echo.
echo   Instale o Python pelo site oficial (python.org). Na primeira tela do instalador,
echo   marque a opção "Add python.exe to PATH" e clique em "Install Now".
echo   Quando terminar, abra este arquivo de novo.
echo.
choice /C SN /N /M "  Abrir a página de download do Python agora? [S/N] "
if errorlevel 2 exit /b 1
start "" "https://www.python.org/downloads/windows/"
exit /b 1
