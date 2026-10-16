# YDK Overlay Translator - Persistent Windows.Media.Ocr Worker (v1.2.2)
# Reads image payloads from stdin (either "B64:<base64_png>" or a file path) and outputs a single-line JSON array of OCR lines.
# Uses in-memory MemoryStream -> IRandomAccessStream so ZERO file locks are ever held on disk (prevents OSError [Errno 22] Invalid argument).
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$langEn = New-Object Windows.Globalization.Language("en-US")
if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($langEn)) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langEn)
    $langUsed = "en-US"
} else {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    $langUsed = $engine.RecognizerLanguage.LanguageTag
}

Write-Output ("READY:" + $langUsed)

while ($true) {
    $lineIn = [Console]::In.ReadLine()
    if ($null -eq $lineIn -or $lineIn -eq "EXIT") {
        break
    }
    $lineIn = $lineIn.Trim()
    if ($lineIn.Length -eq 0) {
        Write-Output "[]"
        continue
    }

    $memStream = $null
    $rtStream = $null
    $bitmap = $null
    try {
        [byte[]]$bytes = $null
        if ($lineIn.StartsWith("B64:")) {
            $bytes = [System.Convert]::FromBase64String($lineIn.Substring(4))
        } else {
            if (-not (Test-Path -LiteralPath $lineIn)) {
                Write-Output "[]"
                continue
            }
            $bytes = [System.IO.File]::ReadAllBytes($lineIn)
        }

        $memStream = New-Object System.IO.MemoryStream(,$bytes)
        $rtStream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream([System.IO.Stream]$memStream)
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($rtStream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])

        $linesOut = @()
        foreach ($line in $result.Lines) {
            $words = @($line.Words)
            if ($words.Count -eq 0) { continue }
            $minX = 999999.0
            $minY = 999999.0
            $maxR = 0.0
            $maxB = 0.0
            $wordList = @()
            foreach ($w in $words) {
                $r = $w.BoundingRect
                if ($r.X -lt $minX) { $minX = $r.X }
                if ($r.Y -lt $minY) { $minY = $r.Y }
                if (($r.X + $r.Width) -gt $maxR) { $maxR = $r.X + $r.Width }
                if (($r.Y + $r.Height) -gt $maxB) { $maxB = $r.Y + $r.Height }
                $wordList += $w.Text
            }
            $linesOut += [PSCustomObject]@{
                text = ($wordList -join " ")
                x    = [int][Math]::Round($minX)
                y    = [int][Math]::Round($minY)
                w    = [int][Math]::Round($maxR - $minX)
                h    = [int][Math]::Round($maxB - $minY)
            }
        }
        if ($linesOut.Count -eq 0) {
            Write-Output "[]"
        } else {
            $json = ConvertTo-Json -InputObject @($linesOut) -Compress
            if (-not $json.StartsWith("[")) {
                $json = "[" + $json + "]"
            }
            Write-Output $json
        }
    } catch {
        Write-Output "[]"
    } finally {
        if ($null -ne $bitmap) {
            try { $bitmap.Dispose() } catch {}
        }
        if ($null -ne $rtStream) {
            try { $rtStream.Dispose() } catch {}
        }
        if ($null -ne $memStream) {
            try { $memStream.Dispose() } catch {}
        }
    }
}
