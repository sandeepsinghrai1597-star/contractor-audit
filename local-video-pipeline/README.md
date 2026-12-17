# Local AI video pipeline (Wan 2.2 + ComfyUI) for an RTX 3060 12 GB

A free, local, open-source pipeline that gets as close to HappyWan's features as 12 GB of VRAM allows:
text/image → video in 16:9 or 9:16, 20–30 s videos made by chaining clips, character consistency from
a reference image, Hindi/English voiceover plus sound effects, then 2× upscale and 30 fps.

Research date: **17 Dec 2026**. Versions were checked against the live sources that day:
ComfyUI **v0.49.x**, the Comfy-Org `Wan-2.2` repack, QuantStack GGUFs, lightx2v LoRAs `…_4step_1022`.
Wan 2.2 is still the newest *open-weight* base video model in the official Wan-AI Hugging Face org.
Wan 2.5/2.6 are API-only, so they are not used here.

---

## 1. Install (one command)

1. Update the NVIDIA driver (580+ is best: it gets you the CUDA 13 ComfyUI build).
2. Optional but recommended: set a **40 GB page file** (on an SSD if you have one). Quality mode keeps about 26 GB of model weights in RAM.
3. For the Hindi voice: open <https://huggingface.co/ai4bharat/indic-parler-tts>, click **Agree** (approval is automatic), then create a *read* token at <https://huggingface.co/settings/tokens>.
4. Open PowerShell in this folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Root D:\AIVideo -HfToken hf_xxxxx
```

What happens, in plain language:

| Step | What it does | Why |
|---|---|---|
| 1 | Checks the GPU, driver, disk, RAM and page file | Picks the right ComfyUI build and warns you before anything breaks |
| 2 | Installs Git, FFmpeg, 7-Zip and `uv` with winget | Git fetches the add-ons, FFmpeg cuts and joins video, `uv` builds the TTS Python |
| 3 | Downloads **ComfyUI portable** (latest) and switches on its built-in Manager | ComfyUI is the engine that runs Wan. "Portable" means it brings its own Python, so nothing else on your PC changes |
| 4 | Adds the custom nodes ComfyUI-GGUF, VideoHelperSuite, KJNodes and MMAudio | They load compressed models, save MP4s, colour-match clips and make sound effects |
| 5 | Downloads the models (~45 GB) into `ComfyUI\models\…` (table below) | |
| 6 | Downloads RIFE + Real-ESRGAN (ncnn-vulkan `.exe` builds) | They run on the GPU through Vulkan, outside ComfyUI, and stream frames to disk, so a 30 s video never fills your RAM |
| 7 | Builds `tts_env` with Indic Parler-TTS | Kept separate because it needs an older `transformers` than ComfyUI |
| 8 | Writes `pipeline_config.json` and `D:\AIVideo\start_comfyui.bat` | |
| 9 | **End-to-end test:** a 5 s 480p clip with Hindi voice, sound effects, 2× upscale and 30 fps | Proves every part works before you start real projects |

Re-running the script is safe: downloads resume and finished steps are skipped.
`-Models fast` downloads only the 5B model (~19 GB). Use it if you want to start quickly.

### Model files and their folders

All of these go under `D:\AIVideo\ComfyUI_windows_portable\ComfyUI\models\`.

| Folder | File | Size | Source |
|---|---|---|---|
| `text_encoders` | `umt5_xxl_fp8_e4m3fn_scaled.safetensors` | 6.7 GB | [Comfy-Org/Wan-2.2](https://huggingface.co/Comfy-Org/Wan-2.2/tree/main/split_files) |
| `diffusion_models` | `wan2.2_ti2v_5B_fp16.safetensors` | 10.0 GB | Comfy-Org/Wan-2.2 |
| `vae` | `wan2.2_vae.safetensors` (5B) | 1.4 GB | Comfy-Org/Wan-2.2 |
| `vae` | `wan_2.1_vae.safetensors` (14B) | 0.25 GB | Comfy-Org/Wan-2.2 |
| `unet` | `Wan2.2-I2V-A14B-HighNoise-Q4_K_M.gguf` | 9.65 GB | [QuantStack/Wan2.2-I2V-A14B-GGUF](https://huggingface.co/QuantStack/Wan2.2-I2V-A14B-GGUF) |
| `unet` | `Wan2.2-I2V-A14B-LowNoise-Q4_K_M.gguf` | 9.65 GB | QuantStack |
| `loras` | `wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors` | 0.63 GB | [lightx2v/Wan2.2-Distill-Loras](https://huggingface.co/lightx2v/Wan2.2-Distill-Loras) |
| `loras` | `wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors` | 0.74 GB | lightx2v |
| `loras` | `Wan2_2_5B_FastWanFullAttn_lora_rank_128_bf16.safetensors` (`--turbo`) | 0.66 GB | [Kijai/WanVideo_comfy/FastWan](https://huggingface.co/Kijai/WanVideo_comfy/tree/main/FastWan) |
| `mmaudio` | `mmaudio_large_44k_v2_fp16`, `mmaudio_vae_44k_fp16`, `mmaudio_synchformer_fp16`, `apple_DFN5B-CLIP-ViT-H-14-384_fp16` (.safetensors) | 5.1 GB | [Kijai/MMAudio_safetensors](https://huggingface.co/Kijai/MMAudio_safetensors) |
| *(HF cache)* | `ai4bharat/indic-parler-tts` + `google/flan-t5-large` | ~6.8 GB | `D:\AIVideo\hf_cache` |

---

## 2. Use it

Start ComfyUI with `D:\AIVideo\start_comfyui.bat`, or let the script start it for you. Then run
the script with ComfyUI's own Python:

```powershell
$py = "D:\AIVideo\ComfyUI_windows_portable\python_embeded\python.exe"

# 30 s vertical reel with Hindi narration (fast mode)
& $py make_video.py --prompt "A street food vendor in Old Delhi flips parathas, steam, warm evening light" `
  --seconds 30 --ratio 9:16 --voiceover script.txt --mode fast

# Same thing about 5x quicker (experimental 4-step FastWan LoRA)
& $py make_video.py --prompt "..." --seconds 30 --ratio 9:16 --voiceover script.txt --mode fast --turbo

# Product / character consistency: start from your photo, quality mode
& $py make_video.py --image bottle.png --prompt "The perfume bottle rotates slowly on black marble, soft rim light" `
  --seconds 20 --mode quality --sfx-prompt "soft whoosh, glass clink"

# A story: one prompt per line = one per 5 s clip
& $py make_video.py --prompt-file beats.txt --image hero.png --mode quality --seconds 30
```

Useful flags: `--res 480|720`, `--fps 24|30`, `--upscale 1|2`, `--no-interp`, `--speaker Rohit|Divya|Thoma|Mary`,
`--lang hi|en`, `--sfx mmaudio|library|none`, `--anchor` (quality mode, experimental anti-drift), `--fp8` (fast mode,
less VRAM), `--resume --name <same name>` (continue after a crash; finished clips are reused), `--cpu`,
`--selftest` (tests FFmpeg, RIFE, ESRGAN and audio without the Wan models).

Output goes to `D:\AIVideo\output\<name>.mp4`, plus `<name>_report.json` with the real time each stage took.

### How the long-video chaining works

```
clip 1 (T2V or I2V from --image) ──last frame──▶ clip 2 (I2V) ──last frame──▶ clip 3 … ──▶ join (shared frames dropped)
                       every clip is colour-matched (KJNodes ColorMatch) to the reference image / first clip
```
* **Fast mode:** the 5B model does both text-to-video and image-to-video, so clip 1 can start from text alone.
* **Quality mode:** the 14B model only does image-to-video. With no `--image`, the 5B model first makes a single
  frame from your prompt (Wan can do text-to-image), and the 14B animates from it.
* **Your note about FLF2V:** "last frame → next clip's first frame" is plain **I2V** with a start image, and that is what the
  chainer uses. FLF2V (first *and* last frame) is for when you also know the end shot. ComfyUI's
  `WanFirstLastFrameToVideo` node works with the same 14B files if you want to add that later.
* **With a narration,** the video is lengthened automatically to fit it, and the sound effects are ducked while the voice speaks.

### The four workflow JSONs (`workflows/`)

| File | What it is |
|---|---|
| `fast_t2v.json` | Wan 2.2 TI2V-5B, 832×480, 121 frames @24 fps, 20 steps, CPU text encoder |
| `quality_i2v.json` | Wan 2.2 I2V-A14B Q4_K_M, high-noise expert for steps 0–2, low-noise for 2–4, lightx2v LoRAs |
| `long_chainer.json` | 6 chained quality segments (≈30 s) in one graph, each colour-matched, joined into one MP4 |
| `sfx_mmaudio.json` | MMAudio video-to-audio for one clip |

Drag any of them onto the ComfyUI canvas (they are API-format, which the ComfyUI frontend can load). Before loading `quality_i2v` or
`long_chainer`, put an image called `example.png` in `ComfyUI\input`. `make_video.py` builds the same graphs in code
(`workflows/build_workflows.py`); run that file to regenerate the JSONs.

---

## 3. Settings table (tuned for 12 GB)

| Mode | Resolution 16:9 / 9:16 | Frames @ native fps | Steps · CFG · sampler · shift | Est. peak VRAM | RAM |
|---|---|---|---|---|---|
| Fast 480p | 832×480 / 480×832 | 121 @ 24 (5.0 s) | 20 · 5.0 · uni_pc · 8 | ~9–11 GB (ComfyUI offloads part of the 10 GB fp16 weights) | ~16 GB |
| Fast 720p | 1280×704 / 704×1280 | 121 @ 24 | 20 · 5.0 · uni_pc · 8 | ~11.5 GB with offload; **use `--fp8`** → ~8–10 GB | ~18 GB |
| Fast `--turbo` | same as above | 121 @ 24 | 4 · 1.0 · euler · 5 (+FastWan LoRA) | same as fast | same |
| **Quality 480p** | 832×480 / 480×832 | 81 @ 16 (5.1 s) | 4 (2 high + 2 low) · 1.0 · euler/simple · 5 | ~10–11.5 GB (one 9.65 GB expert at a time) | ~26–30 GB → page file |
| Quality 720p | 1280×720 / 720×1280 | 81 @ 16 | same | **over 12 GB**: works only with heavy offload, 3–5× slower, may crash | ~30 GB |

Settings that apply in every mode: the UMT5 text encoder runs **on the CPU** (0 VRAM, ~7 GB RAM). VAE decode is
**tiled** (512 px tiles, 64-frame chunks) so decoding stays under ~3 GB. ComfyUI runs with `--reserve-vram 0.8`
so Windows keeps some VRAM. Before TTS, MMAudio, RIFE and ESRGAN run, the script calls ComfyUI's `/free` so those
tools get the whole GPU (MMAudio uses ~5–6 GB, TTS ~2.5 GB, ESRGAN/RIFE ~1–3 GB).

If you still run out of memory: use `--res 480`, add `--fp8`, close Chrome and games, or swap in
`Q4_K_S` (8.75 GB) or `Q3_K_M` (7.2 GB) GGUFs from the same QuantStack repo. Also change `q_high`/`q_low` in `build_workflows.py`.

**Recommendation:** use **quality 480p + 2× Real-ESRGAN** (= 1664×960). It looks almost as sharp as native 720p at about a quarter of the time, and it won't crash.

---

## 4. Expected time per 5-second clip (RTX 3060 12 GB, Ryzen 5 7600, 32 GB)

These are **estimates** worked out from the compute each model needs and from community reports. They have **not** been
measured on your PC. The install test prints the real figures to `install_test_report.json`. Send them to me and I'll recalibrate.

| Mode | GPU (per 5 s clip) | CPU-only `--cpu` (per 5 s clip) |
|---|---|---|
| Fast 480p | 8–12 min | 5–8 **hours** |
| Fast 480p `--turbo` | 1.5–3 min | 1–1.7 hours |
| Fast 720p | 25–35 min | 15–25 hours |
| Quality 480p | 7–11 min (+2–3 min to load models from the HDD the first time) | 12–20 hours (needs `--force`) |
| Quality 720p | 30–45 min, risky | not practical |

Steps that run after the clips, for a **30 s** video: voiceover ~0.5–1 min, MMAudio ~3–5 min (6 clips), Real-ESRGAN
2× ~5–15 min, RIFE ~2–4 min, mux under 1 min.
**A 30 s, 9:16 fast-480p video with voice comes to roughly 1–1.5 h. With `--turbo` it is about 25–35 min. In quality 480p it is about 1–1.3 h.**

Note: at 480p, fast mode is **not** faster than quality mode. Quality runs only 4 steps without CFG, while fast runs
20 steps with CFG. Fast mode wins when you want 720p, 24 fps native, text-only starts, or less RAM. `--turbo` is the real speed option.

`--cpu` prints these estimates and asks you to confirm before it starts. It refuses quality mode unless you add `--force`. It also replaces RIFE and ESRGAN (which need Vulkan) with FFmpeg's lanczos scaling and `minterpolate`.

---

## 5. Licences: read this before client work

| Part | Licence | Commercial use |
|---|---|---|
| Wan 2.2 (5B, 14B), UMT5, Comfy repacks | Apache-2.0 | ✅ |
| QuantStack GGUF conversions | derived from Apache-2.0 Wan | ✅ |
| lightx2v 4-step LoRAs, FastWan LoRA | Apache-2.0 | ✅ |
| Indic Parler-TTS | Apache-2.0 (gated, auto-approved) | ✅ |
| ComfyUI (GPL-3.0), custom nodes, FFmpeg | GPL/LGPL/MIT | ✅ for the videos you make |
| RIFE ncnn (MIT), Real-ESRGAN (BSD-3) | | ✅ |
| **MMAudio weights** | **CC-BY-NC-4.0** (code is MIT) | ❌ **non-commercial only** |

**MMAudio is the one part that breaks your "commercially usable" rule.** I checked every
video-to-audio model I could find, and none of them is both commercial-safe and able to run on 12 GB:

* ThinkSound says "research and educational purposes only".
* Stable Audio Open uses Stability's community licence.
* HunyuanVideo-Foley allows commercial use under the Tencent Hunyuan Community Licence (not in the EU/UK/South Korea) and runs on 8–12 GB with offload. It isn't wired in here.

For client videos, use **`--sfx library`**: put CC0 sound files in `D:\AIVideo\sfx_library` (for example from freesound.org with the CC0
filter), named after what they contain (`rain_city_ambience.wav`, `crowd_market.wav`, `whoosh_fast.wav`). The script
picks the files whose names match your `--sfx-prompt`, loops them, and ducks them under the voice.

---

## 6. What can't match HappyWan on 12 GB (honest limits + the closest workaround)

| HappyWan feature | Status here | Closest workaround |
|---|---|---|
| Native 720p 14B quality | Too big for 12 GB at a usable speed | 480p 14B + Real-ESRGAN 2× |
| 20–30 s *single continuous take* | Wan makes 5 s per pass | Chaining from the last frame with colour-matching. Expect small changes of motion direction at each 5 s join. Use `--prompt-file` so each clip gets its own beat |
| Strong identity lock over 30 s | Drift grows a little with each clip | `--image` + ColorMatch (always on) + `--anchor` (experimental). Reference-to-video models (Phantom/VACE 14B) don't fit 12 GB well |
| Speech generated *inside* the video, lip-synced | Not available in open Wan 2.2 T2V/I2V | Voiceover on top (done). For a talking presenter, Wan2.2-S2V-14B / InfiniteTalk exist but need heavy offloading at 480p. Ask if you want it added |
| Prompt-matched music | Not included | Add any CC0 track with `--sfx library` |

---

## 7. Files

```
install.ps1                 Windows installer (steps 1-9 above, includes the end-to-end test)
make_video.py               the CLI (standard library only; drives ComfyUI through its HTTP API)
tts_indic.py                Hindi/English voiceover (runs in tts_env)
workflows/build_workflows.py  single source of truth for all ComfyUI graphs
workflows/*.json            the four workflows (API format)
pipeline_config.json        written by the installer (paths)
```

## 8. What was verified, and what still needs your PC

**Verified in a Linux test box:**
* All four workflows, plus the 9:16, 720p, keyframe, colour-match and `--anchor` variants, pass **ComfyUI v0.49's own `/prompt` validator**, with the real custom nodes installed.
* All 13 model URLs and both tool downloads resolve, with the sizes shown above.
* `install.ps1` parses cleanly in PowerShell 7.
* `make_video.py --selftest` runs end to end: 1 clip and 3 chained clips, 9:16 and 16:9, voice + SFX ducking + loudness, the FFmpeg fallback, and the real RIFE + Real-ESRGAN binaries.

**Not verified (no NVIDIA GPU or Windows there):**
* Actual Wan generation, the VRAM and timing numbers above, the Indic Parler-TTS download/inference, and MMAudio inference.
* `install.ps1` has not actually been run on Windows.

The installer's step 9 is that check. Run it before anything else.
