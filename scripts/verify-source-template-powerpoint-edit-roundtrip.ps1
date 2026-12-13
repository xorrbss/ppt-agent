[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Presentation,
    [Parameter(Mandatory = $true)][string]$OutputDirectory
)

$ErrorActionPreference = 'Stop'
$sourcePath = (Resolve-Path -LiteralPath $Presentation).Path
$sourceHash = (Get-FileHash -LiteralPath $sourcePath -Algorithm SHA256).Hash.ToLowerInvariant()
$destination = [IO.Path]::GetFullPath($OutputDirectory)
[IO.Directory]::CreateDirectory($destination) | Out-Null
$copyPath = Join-Path $destination 'office-edit-roundtrip-copy.pptx'
if (Test-Path -LiteralPath $copyPath) { throw 'Use a fresh evidence directory.' }
if ($sourcePath -eq $copyPath) { throw 'The diagnostic copy must differ from the published artifact.' }

function Get-ShapeTextRecords {
    param($Shapes, [int]$Page, [string]$ParentPath = '')
    for ($shapeIndex = 1; $shapeIndex -le $Shapes.Count; $shapeIndex++) {
        $shape = $Shapes.Item($shapeIndex)
        $shapePath = "$ParentPath/$shapeIndex"
        if ($shape.HasTextFrame -eq -1 -and $shape.TextFrame.HasText -eq -1) {
            [PSCustomObject]@{Page = $Page; Path = $shapePath; Text = [string]$shape.TextFrame.TextRange.Text}
        }
        if ([int]$shape.Type -eq 6) {
            Get-ShapeTextRecords -Shapes $shape.GroupItems -Page $Page -ParentPath $shapePath
        }
    }
}

function Get-DeckState {
    param($Deck)
    $records = @()
    $shapes = 0
    for ($page = 1; $page -le $Deck.Slides.Count; $page++) {
        $slide = $Deck.Slides.Item($page)
        $shapes += $slide.Shapes.Count
        $records += @(Get-ShapeTextRecords -Shapes $slide.Shapes -Page $page)
    }
    $encoded = [Text.Encoding]::UTF8.GetBytes(($records | ConvertTo-Json -Depth 4 -Compress))
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { $digest = ([BitConverter]::ToString($hasher.ComputeHash($encoded))).Replace('-', '').ToLowerInvariant() }
    finally { $hasher.Dispose() }
    return [PSCustomObject]@{Pages = $Deck.Slides.Count; Shapes = $shapes; TextRecords = $records; TextDigest = $digest}
}

function Find-RecordedShape {
    param($Deck, $Record)
    $collection = $Deck.Slides.Item($Record.Page).Shapes
    $indices = @($Record.Path.Trim('/').Split('/') | ForEach-Object { [int]$_ })
    for ($part = 0; $part -lt $indices.Count; $part++) {
        $shape = $collection.Item($indices[$part])
        if ($part -lt $indices.Count - 1) { $collection = $shape.GroupItems }
    }
    return $shape
}

$application = $null
$deck = $null
$result = [ordered]@{Status = 'failed'; SourceSha256 = $sourceHash; SourceUnchanged = $false; DiagnosticCopy = $copyPath}
try {
    try { $application = [Runtime.InteropServices.Marshal]::GetActiveObject('PowerPoint.Application') }
    catch { $application = New-Object -ComObject PowerPoint.Application }
    $deck = $application.Presentations.Open($sourcePath, -1, 0, 0)
    $before = Get-DeckState -Deck $deck
    $deck.SaveCopyAs($copyPath, 24)
    $deck.Close()
    $deck = $application.Presentations.Open($copyPath, 0, 0, 0)
    $target = $before.TextRecords | Where-Object { $_.Text.Length -gt 0 } | Select-Object -First 1
    if ($null -eq $target) { throw 'No editable native text shape was found.' }
    $marker = " [office-edit-witness-$([guid]::NewGuid().ToString('N'))]"
    $shape = Find-RecordedShape -Deck $deck -Record $target
    $shape.TextFrame.TextRange.Text = $target.Text + $marker
    $deck.Save()
    $deck.Close()
    $deck = $application.Presentations.Open($copyPath, 0, 0, 0)
    $shape = Find-RecordedShape -Deck $deck -Record $target
    if ([string]$shape.TextFrame.TextRange.Text -cne ($target.Text + $marker)) { throw 'The saved native text edit did not survive reopening.' }
    $result.EditSurvivedReopen = $true
    $shape.TextFrame.TextRange.Text = $target.Text
    $deck.Save()
    $deck.Close()
    $deck = $application.Presentations.Open($copyPath, -1, 0, 0)
    $after = Get-DeckState -Deck $deck
    $result.Pages = $after.Pages
    $result.NativeTextRecords = $after.TextRecords.Count
    $result.RestoredTextDigestMatches = $before.TextDigest -eq $after.TextDigest
    $result.ShapeCountMatches = $before.Shapes -eq $after.Shapes
    $result.PageCountMatches = $before.Pages -eq $after.Pages
    if (-not ($result.RestoredTextDigestMatches -and $result.ShapeCountMatches -and $result.PageCountMatches)) {
        throw 'The restored diagnostic copy differs in text, page count or shape count.'
    }
    $result.Status = 'passed'
}
catch {
    # Raw Office errors can include document bodies; retain only the exception type.
    $result.ErrorType = $_.Exception.GetType().FullName
}
finally {
    if ($null -ne $deck) { try { $deck.Close() } catch {} }
    $result.SourceUnchanged = $sourceHash -eq (Get-FileHash -LiteralPath $sourcePath -Algorithm SHA256).Hash.ToLowerInvariant()
    if (-not $result.SourceUnchanged) { $result.Status = 'failed' }
    $result | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $destination 'office-edit-roundtrip.json') -Encoding UTF8
    $result | Select-Object Status, Pages, NativeTextRecords, EditSurvivedReopen, RestoredTextDigestMatches, ShapeCountMatches, PageCountMatches, SourceUnchanged, ErrorType | ConvertTo-Json -Compress
    # Close only presentations opened above; leave the user's PowerPoint session running.
}
if ($result.Status -ne 'passed') { exit 1 }
