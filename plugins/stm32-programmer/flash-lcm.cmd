@echo off
setlocal
python.exe "%~dp0stm32_programmer.py" program --project "%~dp0..\..\..\2_AddressableFireAlarmControlPanel(FACP)\6_lcm_app" %*
exit /b %errorlevel%
