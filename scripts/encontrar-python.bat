@rem Procura um Python 3.9 ou mais novo e guarda o caminho completo em PY (vazio se não achar).
@rem Uso, de outro .bat:  call "scripts\encontrar-python.bat"
@rem Ordem: o lançador "py" (instalador do python.org), depois "python" e "python3" do PATH.
@rem O atalho "python" da Microsoft Store sem Python instalado não imprime caminho e é ignorado.
@set "PY="
@call :tentar py -3
@if not defined PY call :tentar python
@if not defined PY call :tentar python3
@exit /b 0

:tentar
@set "PYTHONIOENCODING=utf-8"
@for /f "usebackq delims=" %%P in (`%* -c "import sys; print(sys.executable if sys.version_info >= (3, 9) else '')" 2^>nul`) do @if exist "%%P" set "PY=%%P"
@set "PYTHONIOENCODING="
@exit /b 0
