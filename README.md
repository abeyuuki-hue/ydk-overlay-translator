# 🌐 YDK Overlay Translator v1.2.1

**Windows ローカル完結・原文同化インペイント＆スクロール即時追従 フローティング翻訳ツール**  
*(Zero-Token Windows.Media.Ocr + Seamless Background Inpainter + Multi-Tier Token Minimizer)*

![YDK Overlay Translator v1.2.1 Preview](preview_v1_2_1.png)

---

## ✨ 主な特徴 (Key Features)

1. **最初から日本語だったかのような「原文同化インペイント (Seamless In-Place Inpaint)」 (`v1.1.0+`)**
   - 原文英語の周囲ピクセルを行単位（Row-by-row）でサンプリングし、ボタンやヘッダーの縦グラデーションまで維持したまま**英語文字のインクだけを綺麗に消去**します。
   - 原文英語の文字色（白抜き・紺・グレー・青リンク等）と文字の太さ（Bold / Regular）、および**原文のピクセル文字サイズ（1:1 スケール）**を自動抽出し、同じ位置に游ゴシック（Yu Gothic UI）で日本語を描画します。

2. **スクロール時の残像ゼロ！「4層ハイブリッド・スクロール即時消去＆自動再翻訳」 (`v1.2.0+`)**
   - **Layer 1 (Win32 `GetAsyncKeyState`)**: マウスホイールやスクロールキー（`↑`/`↓`/`PgUp`/`PgDn`/`Space`）操作を 75ms 周期で検知し、**0ms で古いオーバーレイを即時消去**します。
   - **Layer 2 (`WH_MOUSE_LL` グローバルフック)**: 非アクティブウィンドウ上のマウスホイール回転も即座にキャッチします。
   - **Layer 3 (パッチ外背景の差分プローブ)**: 翻訳パッチが乗っていない背景領域（隙間）だけを前回キャプチャと比較し、スクロールバーのドラッグやタッチパッド慣性スクロールも検知して消去します。
   - **Layer 4 (`scroll_epoch` 世代管理)**: スクロール中に裏で走っていた古い翻訳スレッドの結果を自動破棄し、スクロール停止（260ms 静止）後に新しい画面位置でクリーン再翻訳します。

3. **完全インメモリ WinRT OCR パイプライン — 「エラー22 (`Errno 22`)」完全撲滅 (`v1.2.1`)**
   - Windows 標準 `Windows.Media.Ocr` を常駐 PowerShell ワーカーで駆動（**OCR トークン消費 0**、1回あたり約 20〜100ms）。
   - キャプチャ画像をディスク上の一時ファイルに一切書き出さず、RAM 上の `BytesIO` + `Base64` ストリームから `.NET MemoryStream` → `AsRandomAccessStream` へ直接流し込む**完全ディスクレス設計**により、連続高速撮影時のファイルロック（`OSError: [Errno 22] Invalid argument`）が 0 件です。

4. **2つの範囲固定モード（投げ縄ドラッグ ＆ ウィンドウ追従ロック）**
   - **`🎯 範囲選択 (投げ縄)`**: スニッピングツールのように画面上の任意矩形をドラッグ選択し、解除するまでその座標を固定監視します。
   - **`🪟 ウィンドウ固定`**: 対象のアプリやブラウザをクリック1回で指定し、ウィンドウを移動・リサイズしても `GetWindowRect` で自動追従します。

5. **トークン消費を極限までゼロに抑える 4段階ゲート**
   - **Gate 1**: マルチスケール画像差分ゲート（`FrameDiffGate`）により、画面変化がないフレームは OCR 前に 100% スキップ。
   - **Gate 2**: Windows ローカル WinRT OCR により画像トークン消費ゼロ。
   - **Gate 3**: SHA-256 正規化翻訳キャッシュ（最大 5,000 文、アトミック保存）により既出テキストの API 通信ゼロ。
   - **Gate 4**: 3つの無料翻訳エンジン（`google_free` / `pc2_ollama` / `gemini_flash`）をワンクリック切替可能。

6. **クリック透過 (`WS_EX_TRANSPARENT`) & 自己映り込み防止 (`WDA_EXCLUDEFROMCAPTURE`)**
   - 翻訳オーバーレイが表示されたままでも、その下のボタンやリンク・テキスト選択をそのままクリック操作できます。

---

## 🚀 クイックスタート (Quick Start)

### 方法 A: 単体実行ファイル（`YDK_Overlay_Translator.exe`）から即起動
`YDK_Overlay_Translator.exe` には Python 本体スクリプトと PowerShell OCR ワーカーがリソースとして内蔵されています。
1. 初回のみ `install_setup.bat` をダブルクリック（`Pillow` / `numpy` の確認とデスクトップショートカット作成を自動実行）。
2. デスクトップの **`YDK Overlay Translator`** アイコン、または `YDK_Overlay_Translator.exe` をダブルクリックして起動します。

### 方法 B: コマンドライン（CLI）から起動
```powershell
# GUI 起動
ydk-overlay

# セルフテスト実行（10連続高速OCRストレステスト & スクロール検知検証）
python ydk_overlay_translator.py --self-test

# Before/After 比較プレビュー画像の出力付きセルフテスト
python ydk_overlay_translator.py --self-test --save-preview preview_v1_2_1.png
```

---

## 🎮 操作パネルの使い方

| ボタン / 設定 | 機能説明 |
| :--- | :--- |
| **`🎯 範囲選択 (投げ縄)`** | 画面全体をクロスヘアでドラッグし、翻訳したい範囲を固定します（シアン色の点線枠が表示されます）。 |
| **`🪟 ウィンドウ固定`** | 翻訳したいウィンドウを1回クリックすると、そのウィンドウ全体に追従ロックします。 |
| **`📸 手動翻訳`** | 固定範囲を今すぐ1回キャプチャし、原文同化オーバーレイを表示します。 |
| **`🔄 AUTO: OFF / ON`** | 自動監視モードの ON/OFF。画面変化やスクロール停止を検知した時だけ自動で再翻訳します。 |
| **`👁 表示中 / 非表示`** | オーバーレイ表示の一時 ON/OFF トグル。 |
| **`✖ 範囲解除`** | 現在の固定範囲とオーバーレイ表示をクリアします。 |
| **`Engine`** | `google_free`（デフォルト・高速無料）/ `pc2_ollama`（ローカルLLM）/ `gemini_flash` から選択。 |
| **`☑ 段落結合`** | 複数行の英文パラグラフを1つの自然な日本語ブロックに結合して翻訳します（UI/ボタン翻訳時は OFF 推奨）。 |

---

## 🔧 ビルド方法 (Building `YDK_Overlay_Translator.exe`)

Windows 標準搭載の .NET Framework C# コンパイラ（`csc.exe`）のみで、外部ビルドツール不要で単体 `.exe` を再ビルドできます：

```powershell
C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /target:winexe /optimize+ `
  /out:YDK_Overlay_Translator.exe `
  /win32icon:ydk_overlay.ico `
  /resource:ydk_overlay_translator.py,ydk_overlay_translator.py `
  /resource:winrt_ocr_worker.ps1,winrt_ocr_worker.ps1 `
  Launcher.cs
```

---

## 📄 ライセンス・開発元
- **開発:** 株式会社YDKリノベーション / やればできるこJAPAN株式会社 (YDK AI System)
- **バージョン:** `v1.2.1` (2026-10-17)
