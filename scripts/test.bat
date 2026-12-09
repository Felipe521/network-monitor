@echo off
chcp 65001 >nul
setlocal EnableExtensions
rem Roda todos os testes automatizados do Network Monitor (o equivalente do test.sh no Windows).
cd /d "%~dp0.."
call "%~dp0encontrar-python.bat"
if not defined PY goto :sem_python
set "STATUS=0"
echo == Backend: Python ==
"%PY%" -m unittest discover -s tests -t . %*
if errorlevel 1 set "STATUS=1"
where node >nul 2>nul
if errorlevel 1 goto :sem_node
echo == Interface: JavaScript ==
node --test tests/js/
if errorlevel 1 set "STATUS=1"
goto :fim

:sem_node
echo Node.js não encontrado: testes de formatação da interface pulados, são opcionais.

:fim
if "%STATUS%"=="0" echo Todos os testes passaram.
if not "%STATUS%"=="0" echo Há testes com falha.
exit /b %STATUS%

:sem_python
echo Python 3.9 ou mais novo não encontrado.
exit /b 1
