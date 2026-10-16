@echo off
chcp 65001 >nul
echo ====================================================================
echo   YDK Overlay Translator v1.2.1 - セットアップ ^& ショートカット作成
echo ====================================================================

echo [1/3] 必須 Python パッケージ (Pillow, numpy) を確認中...
python -c "import PIL, numpy" 2>nul
if %errorlevel% neq 0 (
    echo [+] Pillow / numpy をインストールしています...
    python -m pip install --upgrade Pillow numpy
) else (
    echo [OK] Pillow / numpy はインストール済みです。
)

echo [2/3] デスクトップショートカットを作成中...
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$dt = [Environment]::GetFolderPath('Desktop'); " ^
  "$s = $ws.CreateShortcut((Join-Path $dt 'YDK Overlay Translator.lnk')); " ^
  "$s.TargetPath = Join-Path '%APP_DIR%' 'YDK_Overlay_Translator.exe'; " ^
  "$s.WorkingDirectory = '%APP_DIR%'; " ^
  "$ico = Join-Path '%APP_DIR%' 'ydk_overlay.ico'; " ^
  "if (Test-Path $ico) { $s.IconLocation = $ico }; " ^
  "$s.Description = 'YDK Overlay Translator v1.2.1 - 画面英語→日本語 原文同化オーバーレイ翻訳'; " ^
  "$s.Save()"
echo [OK] デスクトップに「YDK Overlay Translator.lnk」を作成しました。

echo [3/3] セルフテストを実行中...
python "%APP_DIR%\ydk_overlay_translator.py" --self-test

echo ====================================================================
echo   [完了] YDK_Overlay_Translator.exe を起動します！
echo ====================================================================
start "" "%APP_DIR%\YDK_Overlay_Translator.exe"
