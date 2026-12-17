<#
  install.ps1 - one-shot installer for the local Wan 2.2 video pipeline (Windows 11 + NVIDIA).

  Run from this folder in PowerShell:
      powershell -ExecutionPolicy Bypass -File .\install.ps1 -Root D:\AIVideo -HfToken hf_xxx

  -Root      where everything goes (put it on the 2 TB HDD). ~60 GB is downloaded.
  -Models    all | fast | quality   (fast = 5B only, ~19 GB; quality adds the 14B GGUFs)
  -HfToken   a Hugging Face READ token. Needed only for the Indic Parler-TTS voice
             (gated, auto-approved): open https://huggingface.co/ai4bharat/indic-parler-tts,
             click "Agree", then create a token at https://huggingface.co/settings/tokens
  -SkipTTS / -SkipModels / -SkipTest   skip a step (re-running the script is safe; it resumes)

  What it does (each step is explained as it runs):
    1. checks GPU driver, disk space, RAM
    2. installs 7-Zip, Git, FFmpeg and uv with winget (if missing)
    3. downloads ComfyUI portable (latest release) and enables the built-in ComfyUI-Manager
    4. installs custom nodes: ComfyUI-GGUF, VideoHelperSuite, KJNodes, ComfyUI-MMAudio
    5. downloads every model into the right ComfyUI\models\... folder
    6. downloads RIFE + Real-ESRGAN (ncnn-vulkan builds, use the GPU through Vulkan)
    7. builds a separate Python env for Indic Parler-TTS
    8. writes pipeline_config.json + start_comfyui.bat
    9. END-TO-END TEST: 5-second 480p clip with voice, sound, upscale and interpolation
#>
param(
    [string]$Root = "D:\AIVideo",
    [ValidateSet("all", "fast", "quality")][string]$Models = "all",
    [string]$HfToken = $env:HF_TOKEN,
    [switch]$SkipTTS,
    [switch]$SkipModels,
    [switch]$SkipTest
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # makes Invoke-WebRequest much faster
$Here = $PSScriptRoot

function Step($n, $text) { Write-Host "`n=== [$n/9] $text" -ForegroundColor Cyan }
function Info($text) { Write-Host "    $text" }
function Warn($text) { Write-Host "    WARNING: $text" -ForegroundColor Yellow }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
}
function Need-Cmd($cmd, $wingetId) {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
        Info "installing $wingetId ..."
        winget install --id $wingetId -e --accept-source-agreements --accept-package-agreements --silent | Out-Null
        Refresh-Path
    }
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
        throw "$cmd still not found after installing $wingetId. Open a new PowerShell window and re-run."
    }
    Info "$cmd OK"
}
function Get-File($url, $dest, [switch]$Auth) {
    # curl.exe ships with Windows 10/11; -C - resumes broken downloads
    New-Item -ItemType Directory -Force -Path (Split-Path $dest) | Out-Null
    $cargs = @("-L", "--fail", "--retry", "5", "--retry-delay", "5", "-C", "-", "-o", $dest, $url)
    if ($Auth -and $HfToken) { $cargs = @("-H", "Authorization: Bearer $HfToken") + $cargs }
    Info ("-> " + $dest.Replace($Root, '<Root>'))
    & curl.exe @cargs
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne 33) { throw "download failed: $url" }
}

# ---------------------------------------------------------------- 1. checks
Step 1 "Checking hardware"
$smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if (-not $smi) { throw "nvidia-smi not found: install the latest NVIDIA Game Ready/Studio driver first." }
$gpu = (& nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader).Split(",").Trim()
Info "GPU: $($gpu[0]), $($gpu[1]), driver $($gpu[2])"
$driverMajor = [int]($gpu[2].Split(".")[0])
# CUDA 13 build needs driver 580+; otherwise use the CUDA 12.6 build
$Package = if ($driverMajor -ge 580) { "ComfyUI_windows_portable_nvidia.7z" } else { "ComfyUI_windows_portable_nvidia_cu126.7z" }
if ($driverMajor -lt 580) { Warn "driver < 580: using the CUDA 12.6 ComfyUI build (updating the driver is better)." }
$drive = (Split-Path -Qualifier $Root).TrimEnd(":")
$free = [math]::Round((Get-PSDrive $drive).Free / 1GB)
Info "free space on ${drive}: $free GB"
if ($free -lt 90) { Warn "less than 90 GB free on ${drive}: - models + work files need ~80 GB." }
$ram = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
Info "RAM: $ram GB"
$pf = Get-CimInstance Win32_PageFileUsage -ErrorAction SilentlyContinue | Measure-Object AllocatedBaseSize -Sum
if ($Models -ne "fast" -and $pf.Sum -lt 32000) {
    Warn "Quality mode keeps ~26 GB of models in RAM. Set a 40 GB page file (on an SSD if you have one):"
    Info "System > About > Advanced system settings > Performance Settings > Advanced > Virtual memory."
}
New-Item -ItemType Directory -Force -Path $Root | Out-Null

# ---------------------------------------------------------------- 2. tools
Step 2 "Installing 7-Zip, Git, FFmpeg, uv (via winget)"
Need-Cmd "git" "Git.Git"
Need-Cmd "ffmpeg" "Gyan.FFmpeg"
Need-Cmd "uv" "astral-sh.uv"
$SevenZip = "$env:ProgramFiles\7-Zip\7z.exe"
if (-not (Test-Path $SevenZip)) {
    winget install --id 7zip.7zip -e --accept-source-agreements --accept-package-agreements --silent | Out-Null
}
if (-not (Test-Path $SevenZip)) { throw "7-Zip not found at $SevenZip" }
Info "7-Zip OK"

# ---------------------------------------------------------------- 3. ComfyUI
Step 3 "ComfyUI portable (latest release: $Package)"
$Comfy = Join-Path $Root "ComfyUI_windows_portable"
$Py = Join-Path $Comfy "python_embeded\python.exe"
if (-not (Test-Path $Py)) {
    $archive = Join-Path $Root $Package
    Get-File "https://github.com/Comfy-Org/ComfyUI/releases/latest/download/$Package" $archive
    Info "extracting (a few minutes on an HDD) ..."
    & $SevenZip x $archive "-o$Root" -y | Out-Null
    if (-not (Test-Path $Py)) { throw "extraction failed - $Py missing" }
    Remove-Item $archive
} else { Info "already installed (update it later from ComfyUI-Manager or the update folder)" }
$ver = & $Py -c "import sys; sys.path.insert(0, r'$Comfy\ComfyUI'); import comfyui_version as v; print(v.__version__)"
Info "ComfyUI version $ver"
$mgrReq = Join-Path $Comfy "ComfyUI\manager_requirements.txt"
if (Test-Path $mgrReq) {
    Info "enabling built-in ComfyUI-Manager"
    & $Py -s -m pip install -q -r $mgrReq
}

# ---------------------------------------------------------------- 4. custom nodes
Step 4 "Custom nodes"
$Nodes = Join-Path $Comfy "ComfyUI\custom_nodes"
$repos = @(
    "https://github.com/city96/ComfyUI-GGUF",                  # loads .gguf quantized Wan 14B
    "https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite", # load/save MP4
    "https://github.com/kijai/ComfyUI-KJNodes",                # ColorMatch (anti-drift)
    "https://github.com/kijai/ComfyUI-MMAudio"                 # video-to-sound effects
)
if (-not (Test-Path $mgrReq)) { $repos += "https://github.com/Comfy-Org/ComfyUI-Manager" }
foreach ($r in $repos) {
    $name = Split-Path $r -Leaf
    $dir = Join-Path $Nodes $name
    if (Test-Path $dir) { git -C $dir pull --ff-only -q } else { git clone -q --depth 1 $r $dir }
    $req = Join-Path $dir "requirements.txt"
    if (Test-Path $req) { & $Py -s -m pip install -q -r $req }
    Info "$name OK"
}

# ---------------------------------------------------------------- 5. models
Step 5 "Models ($Models) -> $Comfy\ComfyUI\models"
$M = Join-Path $Comfy "ComfyUI\models"
$HF = "https://huggingface.co"
$list = @(
    # [folder, file, url]   - shared
    @("text_encoders", "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "$HF/Comfy-Org/Wan-2.2/resolve/main/split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors"),
    @("diffusion_models", "wan2.2_ti2v_5B_fp16.safetensors", "$HF/Comfy-Org/Wan-2.2/resolve/main/split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors"),
    @("vae", "wan2.2_vae.safetensors", "$HF/Comfy-Org/Wan-2.2/resolve/main/split_files/vae/wan2.2_vae.safetensors"),
    @("loras", "Wan2_2_5B_FastWanFullAttn_lora_rank_128_bf16.safetensors", "$HF/Kijai/WanVideo_comfy/resolve/main/FastWan/Wan2_2_5B_FastWanFullAttn_lora_rank_128_bf16.safetensors"),
    @("mmaudio", "mmaudio_large_44k_v2_fp16.safetensors", "$HF/Kijai/MMAudio_safetensors/resolve/main/mmaudio_large_44k_v2_fp16.safetensors"),
    @("mmaudio", "mmaudio_vae_44k_fp16.safetensors", "$HF/Kijai/MMAudio_safetensors/resolve/main/mmaudio_vae_44k_fp16.safetensors"),
    @("mmaudio", "mmaudio_synchformer_fp16.safetensors", "$HF/Kijai/MMAudio_safetensors/resolve/main/mmaudio_synchformer_fp16.safetensors"),
    @("mmaudio", "apple_DFN5B-CLIP-ViT-H-14-384_fp16.safetensors", "$HF/Kijai/MMAudio_safetensors/resolve/main/apple_DFN5B-CLIP-ViT-H-14-384_fp16.safetensors")
)
$quality = @(
    @("unet", "Wan2.2-I2V-A14B-HighNoise-Q4_K_M.gguf", "$HF/QuantStack/Wan2.2-I2V-A14B-GGUF/resolve/main/HighNoise/Wan2.2-I2V-A14B-HighNoise-Q4_K_M.gguf"),
    @("unet", "Wan2.2-I2V-A14B-LowNoise-Q4_K_M.gguf", "$HF/QuantStack/Wan2.2-I2V-A14B-GGUF/resolve/main/LowNoise/Wan2.2-I2V-A14B-LowNoise-Q4_K_M.gguf"),
    @("loras", "wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors", "$HF/lightx2v/Wan2.2-Distill-Loras/resolve/main/wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors"),
    @("loras", "wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors", "$HF/lightx2v/Wan2.2-Distill-Loras/resolve/main/wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors"),
    @("vae", "wan_2.1_vae.safetensors", "$HF/Comfy-Org/Wan-2.2/resolve/main/split_files/vae/wan_2.1_vae.safetensors")
)
if ($Models -ne "fast") { $list += $quality }
if (-not $SkipModels) {
    foreach ($m in $list) { Get-File $m[2] (Join-Path $M "$($m[0])\$($m[1])") }
} else { Info "skipped" }

# ---------------------------------------------------------------- 6. RIFE + Real-ESRGAN
Step 6 "RIFE (frame interpolation) + Real-ESRGAN (upscaling)"
$Tools = Join-Path $Root "tools"
$Rife = Join-Path $Tools "rife-ncnn-vulkan-20221029-windows\rife-ncnn-vulkan.exe"
$Esr = Join-Path $Tools "realesrgan\realesrgan-ncnn-vulkan.exe"
if (-not (Test-Path $Rife)) {
    $z = Join-Path $Tools "rife.zip"
    Get-File "https://github.com/nihui/rife-ncnn-vulkan/releases/download/20221029/rife-ncnn-vulkan-20221029-windows.zip" $z
    Expand-Archive $z -DestinationPath $Tools -Force; Remove-Item $z
}
if (-not (Test-Path $Esr)) {
    $z = Join-Path $Tools "esrgan.zip"
    Get-File "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesrgan-ncnn-vulkan-20220424-windows.zip" $z
    Expand-Archive $z -DestinationPath (Join-Path $Tools "realesrgan") -Force; Remove-Item $z
}
Info "RIFE: $(Test-Path $Rife)   Real-ESRGAN: $(Test-Path $Esr)"

# ---------------------------------------------------------------- 7. TTS env
Step 7 "Voice: Indic Parler-TTS env (Hindi + English)"
$TtsEnv = Join-Path $Root "tts_env"
$TtsPy = Join-Path $TtsEnv "Scripts\python.exe"
$HfHome = Join-Path $Root "hf_cache"
[Environment]::SetEnvironmentVariable("HF_HOME", $HfHome, "User")   # keep model cache on the HDD
$env:HF_HOME = $HfHome
if ($HfToken) { $env:HF_TOKEN = $HfToken; [Environment]::SetEnvironmentVariable("HF_TOKEN", $HfToken, "User") }
if (-not $SkipTTS) {
    if (-not (Test-Path $TtsPy)) { uv venv --python 3.11 $TtsEnv }
    uv pip install --python $TtsPy -q torch --index-url https://download.pytorch.org/whl/cu126
    uv pip install --python $TtsPy -q "git+https://github.com/huggingface/parler-tts.git" soundfile numpy
    if ($HfToken) {
        Info "downloading ai4bharat/indic-parler-tts (~3.8 GB) + its description encoder ..."
        & $TtsPy -c "from huggingface_hub import snapshot_download as s; s('ai4bharat/indic-parler-tts'); s('google/flan-t5-large')"
    } else {
        Warn "no -HfToken: accept the model terms at huggingface.co/ai4bharat/indic-parler-tts and re-run with -HfToken."
    }
} else { Info "skipped" }

# ---------------------------------------------------------------- 8. config + launcher
Step 8 "Writing pipeline_config.json and start_comfyui.bat"
$cfg = [ordered]@{
    server      = "http://127.0.0.1:8188"
    comfy_dir   = $Comfy
    tts_python  = $TtsPy
    rife        = $Rife
    realesrgan  = $Esr
    ffmpeg      = "ffmpeg"
    ffprobe     = "ffprobe"
    work_dir    = (Join-Path $Root "work")
    output_dir  = (Join-Path $Root "output")
    sfx_library = (Join-Path $Root "sfx_library")
}
$cfg | ConvertTo-Json | Set-Content -Encoding UTF8 (Join-Path $Here "pipeline_config.json")
New-Item -ItemType Directory -Force -Path $cfg.work_dir, $cfg.output_dir, $cfg.sfx_library | Out-Null
$mgrFlag = if (Test-Path $mgrReq) { " --enable-manager" } else { "" }
@"
@echo off
rem --reserve-vram keeps ~0.8 GB free for Windows so the desktop does not freeze
cd /d "$Comfy"
.\python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build --reserve-vram 0.8$mgrFlag
pause
"@ | Set-Content -Encoding ASCII (Join-Path $Root "start_comfyui.bat")
$wfDir = Join-Path $Comfy "ComfyUI\user\default\workflows"
New-Item -ItemType Directory -Force -Path $wfDir | Out-Null
Copy-Item -Force (Join-Path $Here "workflows\*.json") $wfDir
Info "done. Workflows are also in the ComfyUI sidebar (Workflows tab)."

# ---------------------------------------------------------------- 9. end-to-end test
Step 9 "END-TO-END TEST: 5 s, 480p, fast mode, voice + sound + 2x upscale + 30 fps"
if ($SkipTest) { Info "skipped"; exit 0 }
$testTxt = Join-Path $Root "work\test_voice_hi.txt"
"नमस्ते! यह मेरा पहला लोकल एआई वीडियो है।" | Set-Content -Encoding UTF8 $testTxt
$voiceArgs = if ($SkipTTS -or -not $HfToken) { @() } else { @("--voiceover", $testTxt) }
$sw = [Diagnostics.Stopwatch]::StartNew()
& $Py (Join-Path $Here "make_video.py") --prompt "A cup of masala chai on a wooden table, steam rising, morning sunlight, slow camera push-in" `
    --seconds 5 --res 480 --ratio 16:9 --mode fast --sfx mmaudio --sfx-prompt "steam, birds chirping, quiet kitchen" `
    --name install_test @voiceArgs
if ($LASTEXITCODE -ne 0) { throw "End-to-end test FAILED - read the messages above." }
Write-Host "`nTEST PASSED in $([math]::Round($sw.Elapsed.TotalMinutes,1)) min -> $($cfg.output_dir)\install_test.mp4" -ForegroundColor Green
Write-Host "Report with per-stage timings: $($cfg.output_dir)\install_test_report.json"
