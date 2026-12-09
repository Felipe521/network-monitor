@echo off
chcp 65001 >nul
setlocal EnableExtensions
rem Copia o banco de dados do monitor para um arquivo com data, sem precisar fechar o aplicativo.
rem Uso: scripts\backup.bat [pasta de destino]   (padrão: pasta "backups" dentro do projeto)
cd /d "%~dp0.."
call "%~dp0encontrar-python.bat"
if not defined PY (
  echo Python 3.9 ou mais novo não encontrado.
  exit /b 1
)
"%PY%" -m netmon.backup %*
