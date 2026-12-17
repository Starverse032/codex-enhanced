@echo off
setlocal
if defined CE_PYTHON if exist "%CE_PYTHON%" (
  "%CE_PYTHON%" -I -B "%~dp0mcp_server.py"
  exit /b %ERRORLEVEL%
)
if defined LOCALAPPDATA (
  for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python*") do (
    if exist "%%~fD\python.exe" (
      "%%~fD\python.exe" -I -B "%~dp0mcp_server.py"
      exit /b %ERRORLEVEL%
    )
  )
)
python -I -B "%~dp0mcp_server.py"
exit /b %ERRORLEVEL%
