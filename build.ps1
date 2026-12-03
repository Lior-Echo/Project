# 打包成单文件 exe
# 用法：powershell -ExecutionPolicy Bypass -File build.ps1

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "检查依赖..." -ForegroundColor Cyan
python -m pip install --quiet pyinstaller pystray pillow

Write-Host "开始打包..." -ForegroundColor Cyan
python -m PyInstaller --noconfirm --clean --onefile --windowed --name DesktopNote `
    --icon note.ico `
    --hidden-import pystray._win32 `
    --hidden-import PIL.Image `
    --add-data "note.ico;." `
    todo.py

if (Test-Path "dist\DesktopNote.exe") {
    $size = [math]::Round((Get-Item "dist\DesktopNote.exe").Length / 1MB, 2)
    Write-Host "打包完成: dist\DesktopNote.exe ($size MB)" -ForegroundColor Green
} else {
    Write-Host "打包失败" -ForegroundColor Red
    exit 1
}
