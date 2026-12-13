@echo off
setlocal
set "settings=C:\users\Public\AppData\Roaming\CageProbe"
set "documents=C:\users\Public\Documents"
if not exist "%settings%" mkdir "%settings%" || exit /b 41
if not exist "%documents%" mkdir "%documents%" || exit /b 42
if not exist "%settings%\settings.txt" >"%settings%\settings.txt" echo original setting
if not exist "%documents%\story.txt" >"%documents%\story.txt" echo original document
if not exist "%settings%\settings.txt" exit /b 43
if not exist "%documents%\story.txt" exit /b 44
>"C:\CageProbe\receipt.txt" echo migration probe complete
if not exist "C:\CageProbe\receipt.txt" exit /b 45
exit /b 0
