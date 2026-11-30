@echo off
if not exist ".\MiXeD NaMe.txt" exit /b 41
if exist "C:\CageReceipts\token.txt" exit /b 42
if not exist "%~3" exit /b 43
if exist "I:\0\not-granted.txt" exit /b 44
if exist "Z:\etc\passwd" exit /b 45
if /i not "%PROCESSOR_ARCHITECTURE%"=="%~2" exit /b 46
copy /y "C:\case proof\canonical.txt" "%~3" >NUL 2>NUL
if not errorlevel 1 exit /b 47
reg query "HKCU\Software\CageCoreProof" /v Persisted >NUL
if errorlevel 1 exit /b 48
>"C:\CageReceipts\token.txt" echo CAGE_CASE_OK
echo CAGE_CORE_TASK_COMPLETE
exit /b %1
