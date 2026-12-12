param(
    [Parameter(Mandatory = $true)][string]$Title,
    [switch]$Once,
    [switch]$Send
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Drawing, System.Runtime.WindowsRuntime, UIAutomationClient, UIAutomationTypes, System.Windows.Forms
Add-Type -Path (Join-Path $PSScriptRoot 'qq_desktop_native.cs') -ReferencedAssemblies System.Drawing

$ocrType = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$languageType = [Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]
$streamType = [Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$decoderType = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$ocrResultType = [Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
$recognizer = $ocrType::TryCreateFromLanguage([Activator]::CreateInstance($languageType, 'zh-Hans-CN'))
if ($null -eq $recognizer) { throw 'Windows Simplified Chinese OCR is unavailable.' }

$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetGenericArguments().Length -eq 1 -and
        $_.GetParameters().Length -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1

function Wait-WinRt($Operation, [type]$ResultType) {
    $task = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    $task.GetAwaiter().GetResult()
}

function Get-ChatWindow {
    $qqProcesses = @(Get-Process -Name QQ -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition) |
        Where-Object {
            try {
                ($qqProcesses -contains $_.Current.ProcessId) -and $_.Current.Name -ceq $Title -and
                    $_.Current.ClassName -eq 'Chrome_WidgetWin_1' -and -not $_.Current.IsOffscreen
            } catch [System.Windows.Automation.ElementNotAvailableException] { $false }
        }
}

function Get-OcrLines([System.Drawing.Bitmap]$Picture, [System.Drawing.Rectangle]$Crop, [double]$Factor, [switch]$LeftOnly) {
    $scale = [Math]::Min($Factor, $ocrType::MaxImageDimension / [double][Math]::Max($Crop.Width, $Crop.Height))
    $dest = [System.Drawing.Rectangle]::new(0, 0, [int]($Crop.Width * $scale), [int]($Crop.Height * $scale))
    $scaled = [System.Drawing.Bitmap]::new($dest.Width, $dest.Height, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
    $attrs = [System.Drawing.Imaging.ImageAttributes]::new()
    $graphics = [System.Drawing.Graphics]::FromImage($scaled)
    $colors = [System.Drawing.Imaging.ColorMatrix]::new()
    $colors.Matrix00 = $colors.Matrix11 = $colors.Matrix22 = -1
    $colors.Matrix40 = $colors.Matrix41 = $colors.Matrix42 = 1
    $attrs.SetColorMatrix($colors)

    $stream = [Activator]::CreateInstance($streamType)
    $managedStream = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForWrite($stream)
    try {
        $graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $graphics.DrawImage($Picture, $dest, $Crop.X, $Crop.Y, $Crop.Width, $Crop.Height, [System.Drawing.GraphicsUnit]::Pixel, $attrs)
        $scaled.Save($managedStream, [System.Drawing.Imaging.ImageFormat]::Png)
        $managedStream.Flush()
        $stream.Seek(0)
        $decoder = Wait-WinRt ($decoderType::CreateAsync($stream)) $decoderType
        $softwareBitmap = Wait-WinRt ($decoder.GetSoftwareBitmapAsync()) $bitmapType
        try { $result = Wait-WinRt ($recognizer.RecognizeAsync($softwareBitmap)) $ocrResultType }
        finally { $softwareBitmap.Dispose() }

        foreach ($line in $result.Lines) {
            $words = @($line.Words)
            if (-not $words.Count) { continue }
            $first = $words[0].BoundingRect
            $left = $Crop.X + $first.X / $scale
            if ($LeftOnly -and $left -gt $Picture.Width * 0.19) { continue }
            $text = ($line.Text -replace '(?<=\p{IsCJKUnifiedIdeographs})\s+(?=\p{IsCJKUnifiedIdeographs})', '').Trim()
            if ($text -notmatch '[\p{L}\p{N}]') { continue }
            [pscustomobject]@{ y = $Crop.Y + $first.Y / $scale; text = $text }
        }
    } finally {
        $graphics.Dispose()
        $attrs.Dispose()
        $scaled.Dispose()
        $managedStream.Dispose()
        $stream.Dispose()
    }
}

function Get-IncomingLines([System.Drawing.Bitmap]$Picture, [int]$Bottom) {
    $top = [int]($Picture.Height * 0.134)
    $bubbles = @([QQWindowCapture]::IncomingBubbles($Picture, $top, $Bottom))
    if ($bubbles.Count) {
        foreach ($bubble in $bubbles) {
            $lines = @(Get-OcrLines $Picture $bubble 3.0 | Sort-Object y | Select-Object -ExpandProperty text)
            if ($lines.Count) {
                $lines -join ' '
            } else {
                $cropImage = $Picture.Clone($bubble, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
                $encoded = [System.IO.MemoryStream]::new()
                try {
                    $cropImage.Save($encoded, [System.Drawing.Imaging.ImageFormat]::Png)
                    @{ image = [Convert]::ToBase64String($encoded.ToArray()) }
                } finally {
                    $encoded.Dispose()
                    $cropImage.Dispose()
                }
            }
        }
        return
    }
    $crop = [System.Drawing.Rectangle]::new([int]($Picture.Width * 0.068), $top, [int]($Picture.Width * 0.68), $Bottom - $top)
    Get-OcrLines $Picture $crop 1.65 -LeftOnly | Sort-Object y | Select-Object -ExpandProperty text
}

function Get-ChatFrame {
    $windows = @(Get-ChatWindow)
    if ($windows.Count -ne 1) { return @{ status = 'window' } }
    $view = $windows[0].Current
    $handle = [IntPtr]$view.NativeWindowHandle
    $picture = [QQWindowCapture]::Capture($handle)
    if ($null -eq $picture) { return @{ status = 'window' } }
    try {
        $bottom = [QQWindowCapture]::HistoryBottom($picture)
        if (-not $bottom) { return @{ status = 'layout' } }
        return @{
            status = 'ok'
            messages = @(Get-IncomingLines $picture $bottom)
            handle = $handle.ToInt64()
            pid = $view.ProcessId
            width = $picture.Width
            height = $picture.Height
            divider = $bottom
            foreground = [QQWindowCapture]::IsForeground($handle)
            idle_ms = [QQWindowCapture]::IdleMilliseconds()
            captured_at = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
            composer_empty = $Once -and [QQWindowCapture]::ComposerEmpty($picture, [QQWindowCapture]::Composer($picture, $bottom))
            send_button = $Once -and -not [QQWindowCapture]::SendButton($picture, $bottom).IsEmpty
        }
    } finally { $picture.Dispose() }
}

function Send-ChatReply($Request) {
    $windows = @(Get-ChatWindow)
    if ($windows.Count -ne 1) { return @{ status = 'skip'; reason = 'window' } }
    $view = $windows[0].Current
    $handle = [IntPtr]$view.NativeWindowHandle
    if ($handle.ToInt64() -ne $Request.handle -or $view.ProcessId -ne $Request.pid) {
        return @{ status = 'skip'; reason = 'window' }
    }

    $owner = Get-Process -Id $view.ProcessId
    $signature = Get-AuthenticodeSignature -LiteralPath $owner.Path
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Tencent') {
        return @{ status = 'skip'; reason = 'signature' }
    }
    $inputStamp = [QQWindowCapture]::InputStamp()
    $picture = [QQWindowCapture]::Capture($handle)
    if ($null -eq $picture) { return @{ status = 'skip'; reason = 'window' } }
    try {
        $width = $picture.Width
        $height = $picture.Height
        $divider = [QQWindowCapture]::HistoryBottom($picture)
        if ($width -ne $Request.width -or $height -ne $Request.height -or $divider -ne $Request.divider) {
            return @{ status = 'skip'; reason = 'layout' }
        }
        $editor = [QQWindowCapture]::Composer($picture, $divider)
        if (-not [QQWindowCapture]::ComposerEmpty($picture, $editor)) {
            return @{ status = 'skip'; reason = 'draft' }
        }
        $button = [QQWindowCapture]::SendButton($picture, $divider)
        if ($button.IsEmpty) { return @{ status = 'skip'; reason = 'layout' } }
    } finally { $picture.Dispose() }

    # Running desktop monitors from earlier versions may still include the old label.
    $reply = [regex]::Replace([string]$Request.reply, '^(?:\u3010AI\u81ea\u52a8\u56de\u590d\u3011\s*)+', '')
    if ([string]::IsNullOrWhiteSpace($reply) -or $reply.Length -gt 300 -or $reply -match '[\x00-\x1f]') {
        return @{ status = 'skip'; reason = 'text' }
    }

    if (-not [QQWindowCapture]::IsForeground($handle) -and -not [QQWindowCapture]::ActivateIfIdle($handle)) {
        return @{ status = 'skip'; reason = 'focus' }
    }
    if ($inputStamp -lt 0 -or [QQWindowCapture]::IdleMilliseconds() -lt 800) {
        return @{ status = 'skip'; reason = 'busy' }
    }
    $previousClipboard = [System.Windows.Forms.Clipboard]::GetDataObject()
    $ourClipboardSequence = $null
    $draftStaged = $false
    try {
        if ([QQWindowCapture]::InputStamp() -ne $inputStamp) {
            return @{ status = 'skip'; reason = 'busy' }
        }
        $editorX = $editor.Left + [int]($editor.Width * 0.25)
        $editorY = $editor.Top + [int]($editor.Height * 0.35)
        if (-not [QQWindowCapture]::Click($handle, $width, $height, $editorX, $editorY)) {
            return @{ status = 'skip'; reason = 'focus' }
        }
        Start-Sleep -Milliseconds 140
        if (-not [QQWindowCapture]::IsForeground($handle)) { return @{ status = 'skip'; reason = 'focus' } }
        [System.Windows.Forms.Clipboard]::SetText($reply)
        $ourClipboardSequence = [QQWindowCapture]::GetClipboardSequenceNumber()
        $draftStaged = $true
        if (-not [QQWindowCapture]::ControlKey($handle, 0x56)) { return @{ status = 'draft_unconfirmed' } }
        Start-Sleep -Milliseconds 350
        if (-not [QQWindowCapture]::ControlKey($handle, 0x41)) { return @{ status = 'draft_unconfirmed' } }
        Start-Sleep -Milliseconds 100
        if (-not [QQWindowCapture]::ControlKey($handle, 0x43)) { return @{ status = 'draft_unconfirmed' } }

        $copySequence = $ourClipboardSequence
        for ($attempt = 0; $attempt -lt 8 -and $copySequence -eq $ourClipboardSequence; $attempt++) {
            Start-Sleep -Milliseconds 75
            $copySequence = [QQWindowCapture]::GetClipboardSequenceNumber()
        }
        if ($copySequence -eq $ourClipboardSequence -or -not [QQWindowCapture]::IsForeground($handle)) {
            return @{ status = 'draft_unconfirmed' }
        }
        $ourClipboardSequence = $copySequence
        if ([System.Windows.Forms.Clipboard]::GetText() -cne $reply) {
            return @{ status = 'draft_unconfirmed' }
        }

        $verifiedInput = [QQWindowCapture]::InputStamp()
        $matchingWindow = @(Get-ChatWindow)
        if ($matchingWindow.Count -ne 1 -or $matchingWindow[0].Current.NativeWindowHandle -ne $Request.handle -or
            $matchingWindow[0].Current.ProcessId -ne $Request.pid) {
            return @{ status = 'draft_unconfirmed' }
        }
        $staged = [QQWindowCapture]::Capture($handle)
        if ($null -eq $staged) { return @{ status = 'draft_unconfirmed' } }
        try {
            if ($staged.Width -ne $width -or $staged.Height -ne $height -or
                [QQWindowCapture]::HistoryBottom($staged) -ne $divider -or
                [QQWindowCapture]::ComposerEmpty($staged, $editor)) {
                return @{ status = 'draft_unconfirmed' }
            }
            $sendPoint = [QQWindowCapture]::SendButton($staged, $divider)
            if ($sendPoint.IsEmpty -or [Math]::Abs($sendPoint.X - $button.X) -gt 8) {
                return @{ status = 'draft_unconfirmed' }
            }
        } finally { $staged.Dispose() }

        if ([QQWindowCapture]::InputStamp() -ne $verifiedInput -or
            [QQWindowCapture]::GetClipboardSequenceNumber() -ne $ourClipboardSequence -or
            -not [QQWindowCapture]::Click($handle, $width, $height, $button.X, $button.Y)) {
            return @{ status = 'draft_unconfirmed' }
        }

        Start-Sleep -Milliseconds 400
        $confirmation = [QQWindowCapture]::Capture($handle)
        if ($null -eq $confirmation) { return @{ status = 'send_unconfirmed' } }
        try {
            if ($confirmation.Width -ne $width -or $confirmation.Height -ne $height -or
                -not [QQWindowCapture]::ComposerEmpty($confirmation, $editor)) {
                return @{ status = 'send_unconfirmed' }
            }
        } finally { $confirmation.Dispose() }
        return @{ status = 'sent' }
    } catch {
        if ($draftStaged) { return @{ status = 'draft_unconfirmed' } }
        throw
    } finally {
        if ($null -ne $ourClipboardSequence -and [QQWindowCapture]::GetClipboardSequenceNumber() -eq $ourClipboardSequence) {
            try {
                if ($null -eq $previousClipboard) { [System.Windows.Forms.Clipboard]::Clear() }
                else { [System.Windows.Forms.Clipboard]::SetDataObject($previousClipboard, $true) }
            } catch { [Console]::Error.WriteLine('clipboard_restore_failed') }
        }
    }
}

if ($Send) {
    $request = [Console]::ReadLine() | ConvertFrom-Json
    [Console]::WriteLine((Send-ChatReply $request | ConvertTo-Json -Compress))
    exit
}

do {
    [Console]::WriteLine((Get-ChatFrame | ConvertTo-Json -Compress))
    if (-not $Once) { Start-Sleep -Milliseconds 1600 }
} while (-not $Once)
