param(
    [Parameter(Mandatory = $true)][string]$ModelRoot,
    [Parameter(Mandatory = $true)][string]$OutputDirectory,
    [string]$WhisperModelRoot,
    [string]$RuntimeDirectory
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../Common.ps1"
$output = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $output) { throw 'Evaluation output already exists; use a fresh directory.' }
New-Item -ItemType Directory -Path $output | Out-Null
$voice = New-Object -ComObject SAPI.SpVoice
$chineseVoice = @($voice.GetVoices()) | Where-Object { $_.GetDescription() -like '*Huihui*' } | Select-Object -First 1
if ($null -eq $chineseVoice) { throw 'This synthetic probe requires the existing Microsoft Huihui Desktop voice.' }
$voice.Voice = $chineseVoice
$sentences = @(
    '明天下午三点开会，请带上项目报告。今天的天气很好，我们准备测试语音识别。',
    '请在星期五之前完成测试，把结果保存在本地，不要上传聊天记录。',
    '这次会议讨论语音模型的下载大小、运行速度和识别效果。'
)
$inputs = @()
for ($index = 0; $index -lt $sentences.Count; $index++) {
    $path = Join-Path $output ("synthetic-{0}.wav" -f $index)
    $stream = New-Object -ComObject SAPI.SpFileStream
    $stream.Format.Type = 18 # 16 kHz, mono, PCM16
    $stream.Open($path, 3)
    try {
        $voice.AudioOutputStream = $stream
        $null = $voice.Speak($sentences[$index])
    } finally { $stream.Close() }
    $inputs += [ordered]@{ path = $path; authoredText = $sentences[$index]; source = $chineseVoice.GetDescription() }
}
[IO.File]::WriteAllText((Join-Path $output 'inputs.json'), (ConvertTo-Json -InputObject $inputs -Depth 5), (New-Object Text.UTF8Encoding($false)))
$python = Get-ProjectPython
$arguments = @('-I', '-X', 'utf8', (Join-Path $PSScriptRoot 'evaluate.py'), '--model-root',
    [IO.Path]::GetFullPath($ModelRoot), '--directory', $output)
if ($WhisperModelRoot) { $arguments += @('--whisper-model-root', [IO.Path]::GetFullPath($WhisperModelRoot)) }
if ($RuntimeDirectory) { $env:WECHAT_MEMORY_TINYASR_RUNTIME = [IO.Path]::GetFullPath($RuntimeDirectory) }
Invoke-Checked $python $arguments
