#!/usr/bin/env python3
"""
make_video.py - local, open-source "HappyWan-style" video pipeline.

  prompt/image -> Wan 2.2 clips (ComfyUI API) -> chained to any length
  -> Hindi/English voiceover (Indic Parler-TTS) + sound effects (MMAudio
  or a CC0 library) -> 2x upscale (Real-ESRGAN) -> 24/30 fps (RIFE) -> MP4

Examples
  python make_video.py --prompt "A chai seller pours tea at sunrise in Jaipur" --seconds 5 --res 480
  python make_video.py --prompt "..." --seconds 30 --ratio 9:16 --voiceover script.txt --mode fast
  python make_video.py --image product.png --prompt "The bottle rotates slowly" --mode quality --seconds 20
  python make_video.py --selftest            # checks ffmpeg/RIFE/ESRGAN/audio steps without the GPU models

Only the Python standard library is used, so it runs with any Python 3.10+
(the installer uses ComfyUI's own embedded Python).
"""
import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "workflows"))
import build_workflows as W  # noqa: E402

# Expected minutes per 5-second clip on an RTX 3060 12GB / Ryzen 5 7600 (estimates,
# see README). Used for the --cpu warning and the time forecast.
EST_GPU_MIN = {("fast", 480): (8, 12), ("fast", 720): (25, 35),
               ("turbo", 480): (1.5, 3), ("turbo", 720): (5, 8),
               ("quality", 480): (7, 11), ("quality", 720): (30, 45)}
EST_CPU_MIN = {("fast", 480): (300, 480), ("fast", 720): (900, 1500),
               ("turbo", 480): (60, 100), ("turbo", 720): (200, 320),
               ("quality", 480): (720, 1200), ("quality", 720): (3000, 5000)}

T0 = time.time()
TIMINGS = {}


def log(msg):
    m, s = divmod(int(time.time() - T0), 60)
    print(f"[{m:3d}:{s:02d}] {msg}", flush=True)


class Stage:
    def __init__(self, name):
        self.name = name

    def __enter__(self):
        self.t = time.time()
        log(f"== {self.name}")

    def __exit__(self, *exc):
        TIMINGS[self.name] = round(time.time() - self.t, 1)
        log(f"   {self.name} done in {TIMINGS[self.name]:.0f}s")


# ------------------------------------------------------------------ config
def load_config():
    cfg = {
        "server": "http://127.0.0.1:8188",
        "comfy_dir": "",
        "tts_python": "",
        "rife": "",
        "realesrgan": "",
        "ffmpeg": "ffmpeg",
        "ffprobe": "ffprobe",
        "work_dir": os.path.join(HERE, "work"),
        "output_dir": os.path.join(HERE, "output"),
        "sfx_library": os.path.join(HERE, "sfx_library"),
    }
    path = os.path.join(HERE, "pipeline_config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            cfg.update({k: v for k, v in json.load(f).items() if v})
    return cfg


def run(cmd, quiet=True):
    """Run a command; show its output only when it fails."""
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(" ".join(str(c) for c in cmd))
        print(r.stdout[-3000:], r.stderr[-3000:])
        raise SystemExit(f"Command failed: {os.path.basename(str(cmd[0]))}")
    return r.stdout if quiet else r


def duration(cfg, path):
    out = run([cfg["ffprobe"], "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", path])
    return float(out.strip())


def which(path):
    return bool(path) and (os.path.exists(path) or shutil.which(path) is not None)


# ------------------------------------------------------------------ ComfyUI client
class Comfy:
    def __init__(self, base):
        self.base = base.rstrip("/")
        self.client_id = str(uuid.uuid4())

    def _req(self, path, data=None, headers=None, timeout=60):
        req = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()

    def get_json(self, path):
        return json.loads(self._req(path))

    def post_json(self, path, obj):
        return self._req(path, json.dumps(obj).encode(), {"Content-Type": "application/json"})

    def alive(self):
        try:
            return self.get_json("/system_stats")
        except Exception:
            return None

    def free(self):
        """Ask ComfyUI to unload models so TTS / RIFE / ESRGAN get the VRAM."""
        try:
            self.post_json("/free", {"unload_models": True, "free_memory": True})
        except Exception:
            pass

    def upload_image(self, path):
        boundary = uuid.uuid4().hex
        name = os.path.basename(path)
        with open(path, "rb") as f:
            payload = f.read()
        body = b"".join([
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\n"
            f"Content-Type: image/png\r\n\r\n".encode(), payload, b"\r\n",
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n".encode(),
            f"--{boundary}--\r\n".encode()])
        r = json.loads(self._req("/upload/image", body,
                                 {"Content-Type": f"multipart/form-data; boundary={boundary}"}))
        return (r.get("subfolder") + "/" if r.get("subfolder") else "") + r["name"]

    def queue(self, wf):
        try:
            r = json.loads(self.post_json("/prompt", {"prompt": wf, "client_id": self.client_id}))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            raise SystemExit("ComfyUI rejected the workflow (usually a missing model file or "
                             "custom node):\n" + detail[:3000])
        return r["prompt_id"]

    def wait(self, pid, label, est=None):
        start, last = time.time(), 0
        while True:
            h = self.get_json(f"/history/{pid}")
            if pid in h:
                entry = h[pid]
                st = entry.get("status", {})
                if st.get("status_str") == "error":
                    msgs = [m for m in st.get("messages", []) if m[0] == "execution_error"]
                    text = json.dumps(msgs[-1][1] if msgs else st)[:3000]
                    hint = ""
                    if "out of memory" in text.lower() or "allocation" in text.lower():
                        hint = ("\nGPU ran out of memory. Try: --res 480, close the browser/games, "
                                "--fp8 (fast mode), or Q4_K_S/Q3_K_M GGUFs (quality mode).")
                    raise SystemExit(f"{label}: ComfyUI error\n{text}{hint}")
                if st.get("completed") or entry.get("outputs"):
                    return entry
            el = time.time() - start
            if el - last >= 30:
                last = el
                extra = f" (expected ~{est[0]:.0f}-{est[1]:.0f} min)" if est else ""
                log(f"   {label}: {el / 60:.1f} min elapsed{extra}")
            time.sleep(2)

    def download(self, info, dest):
        q = urllib.parse.urlencode({"filename": info["filename"], "subfolder": info.get("subfolder", ""),
                                    "type": info.get("type", "output")})
        data = self._req("/view?" + q, timeout=600)
        with open(dest, "wb") as f:
            f.write(data)
        return dest


def outputs_of(entry, key):
    """All files of one kind ('gifs' = VHS videos, 'images', 'audio') in a history entry."""
    found = []
    for node_out in entry.get("outputs", {}).values():
        found += node_out.get(key, [])
    return found


def ensure_server(cfg, args):
    c = Comfy(cfg["server"])
    stats = c.alive()
    if not stats and cfg["comfy_dir"] and os.path.isdir(cfg["comfy_dir"]):
        py = os.path.join(cfg["comfy_dir"], "python_embeded", "python.exe")
        main = os.path.join(cfg["comfy_dir"], "ComfyUI", "main.py")
        port = urllib.parse.urlparse(cfg["server"]).port or 8188
        cmd = [py, "-s", main, "--windows-standalone-build", "--disable-auto-launch",
               "--port", str(port)]
        cmd += ["--cpu"] if args.cpu else ["--reserve-vram", "0.8"]
        log("Starting ComfyUI: " + " ".join(cmd))
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        subprocess.Popen(cmd, cwd=cfg["comfy_dir"], creationflags=flags)
        for _ in range(120):
            time.sleep(2)
            stats = c.alive()
            if stats:
                break
    if not stats:
        raise SystemExit(f"ComfyUI is not reachable at {cfg['server']}. Start it with "
                         "run_nvidia_gpu.bat (or run_cpu.bat for --cpu) and try again.")
    devices = stats.get("devices", [])
    on_cpu = all(d.get("type") == "cpu" for d in devices) if devices else False
    if args.cpu and not on_cpu:
        raise SystemExit("--cpu was given but ComfyUI is running on the GPU. Close the ComfyUI "
                         "window, then re-run (the script starts it in CPU mode) or use run_cpu.bat.")
    if not args.cpu and on_cpu:
        log("WARNING: ComfyUI is running in CPU mode - this will be extremely slow. "
            "Restart it with run_nvidia_gpu.bat, or pass --cpu to acknowledge.")
    if devices and not on_cpu:
        d = devices[0]
        log(f"ComfyUI GPU: {d.get('name')} ({d.get('vram_total', 0) / 2**30:.1f} GB VRAM)")
    return c


# ------------------------------------------------------------------ planning
def plan(args):
    p = W.preset(args.mode, args.res, args.ratio)
    fps, frames = p["fps"], p["frames"]
    need = max(1, round(args.seconds * fps))
    # clip 1 gives `frames` frames, every next clip adds frames-1 (first frame is shared)
    n = 1 if need <= frames else 1 + math.ceil((need - frames) / (frames - 1))
    return p, n


def est_key(args):
    return ("turbo" if (args.mode == "fast" and args.turbo) else args.mode, args.res)


def cpu_gate(args, n):
    lo, hi = EST_CPU_MIN[est_key(args)]
    print("\n" + "!" * 72)
    print(f"  CPU-ONLY MODE: Wan {args.mode} {args.res}p, {n} clip(s) of ~5 s.")
    print(f"  Expected time: {lo * n / 60:.0f}-{hi * n / 60:.0f} HOURS on a Ryzen 5 7600 "
          f"(vs {EST_GPU_MIN[est_key(args)][0] * n:.0f}-{EST_GPU_MIN[est_key(args)][1] * n:.0f} min on the RTX 3060).")
    print("  RAM: 32 GB is enough for fast 480p; quality mode needs ~30 GB+ and may swap.")
    print("  Tip: test with --seconds 2 --res 480 --turbo first.")
    print("!" * 72 + "\n")
    if args.mode == "quality" and not args.force:
        raise SystemExit("Quality mode on CPU takes 12+ hours per clip. Add --force if you really want it.")
    if not args.yes:
        if input("Continue? [y/N] ").strip().lower() != "y":
            raise SystemExit("Cancelled.")


# ------------------------------------------------------------------ stages
def make_voice(cfg, args, work, comfy):
    out = os.path.join(work, "voice.wav")
    if args.resume and os.path.exists(out):
        return out
    if args.selftest and not which(cfg["tts_python"]):
        run([cfg["ffmpeg"], "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=4", out])
        return out
    if not which(cfg["tts_python"]):
        raise SystemExit("TTS Python not found (tts_python in pipeline_config.json). Re-run install.ps1.")
    if comfy:
        comfy.free()
    cmd = [cfg["tts_python"], os.path.join(HERE, "tts_indic.py"), "--text-file", args.voiceover,
           "--out", out, "--lang", args.lang, "--device", "cpu" if args.cpu else "cuda"]
    if args.speaker:
        cmd += ["--speaker", args.speaker]
    r = subprocess.run(cmd)
    if r.returncode != 0:
        raise SystemExit("Voiceover failed (see messages above).")
    return out


def selftest_clip(cfg, p, path, last_png, idx):
    run([cfg["ffmpeg"], "-y", "-f", "lavfi", "-i",
         f"testsrc2=s={p['w']}x{p['h']}:r={p['fps']},hue=h={idx * 40}",
         "-frames:v", str(p["frames"]), "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", path])
    run([cfg["ffmpeg"], "-y", "-sseof", "-0.1", "-i", path, "-update", "1", "-frames:v", "1", last_png])


def generate_clips(cfg, args, comfy, work, p, n):
    prompts = [args.prompt] if args.prompt else []
    if args.prompt_file:
        with open(args.prompt_file, encoding="utf-8-sig") as f:
            prompts = [ln.strip() for ln in f if ln.strip()]
    if not prompts:
        raise SystemExit("Give --prompt or --prompt-file.")
    prompts += [prompts[-1]] * (n - len(prompts))

    start_name = ref_name = None
    if args.image and not args.selftest:
        start_name = comfy.upload_image(os.path.abspath(args.image))
        ref_name = None if args.no_colormatch else start_name

    est = EST_GPU_MIN[est_key(args)] if not args.cpu else EST_CPU_MIN[est_key(args)]

    # Quality mode is image-to-video only: make an opening keyframe with the 5B model.
    if args.mode == "quality" and not start_name and not args.selftest:
        kf = os.path.join(work, "keyframe.png")
        if not (args.resume and os.path.exists(kf)):
            with Stage("keyframe (Wan 5B text-to-image)"):
                wf = W.fast_workflow(prompts[0], args.negative, args.res, args.ratio, args.seed,
                                     frames=1, prefix="aivideo/keyframe", fp8=args.fp8)
                e = comfy.wait(comfy.queue(wf), "keyframe")
                comfy.download(outputs_of(e, "images")[0], kf)
        start_name = comfy.upload_image(kf)

    clips = []
    for i in range(n):
        clip = os.path.join(work, f"clip_{i:03d}.mp4")
        last = os.path.join(work, f"clip_{i:03d}_last.png")
        if args.resume and os.path.exists(clip) and os.path.exists(last):
            log(f"clip {i + 1}/{n}: reusing {os.path.basename(clip)}")
        elif args.selftest:
            selftest_clip(cfg, p, clip, last, i)
        else:
            with Stage(f"clip {i + 1}/{n} ({args.mode} {p['w']}x{p['h']}, {p['frames']} frames)"):
                seed = args.seed + i
                prefix = f"aivideo/clip_{i:03d}"
                if args.mode == "fast":
                    wf = W.fast_workflow(prompts[i], args.negative, args.res, args.ratio, seed,
                                         start_image=start_name, ref_image=ref_name, prefix=prefix,
                                         fp8=args.fp8, turbo=args.turbo)
                else:
                    wf = W.quality_workflow(prompts[i], start_name, args.negative, args.res,
                                            args.ratio, seed, ref_image=ref_name,
                                            anchor=args.anchor, prefix=prefix)
                e = comfy.wait(comfy.queue(wf), f"clip {i + 1}/{n}", est)
                comfy.download(outputs_of(e, "gifs")[0], clip)
                comfy.download(outputs_of(e, "images")[0], last)
        clips.append(clip)
        if i + 1 < n and not args.selftest:
            # the next clip starts exactly where this one ended
            start_name = comfy.upload_image(last)
            if ref_name is None and not args.no_colormatch:
                ref_name = comfy.upload_image(os.path.join(work, "clip_000_last.png"))
    return clips


def concat_clips(cfg, clips, out, fps, seconds):
    inputs, parts = [], []
    for i, c in enumerate(clips):
        inputs += ["-i", c]
        trim = "trim=start_frame=1," if i else ""  # drop duplicated first frame
        parts.append(f"[{i}:v]{trim}setpts=PTS-STARTPTS[v{i}]")
    graph = ";".join(parts) + ";" + "".join(f"[v{i}]" for i in range(len(clips)))
    graph += f"concat=n={len(clips)}:v=1:a=0,trim=duration={seconds:.3f}[out]"
    run([cfg["ffmpeg"], "-y", *inputs, "-filter_complex", graph, "-map", "[out]",
         "-r", str(fps), "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", out])
    return out


def sfx_mmaudio(cfg, args, comfy, work, clips, fps):
    parts = []
    text = args.sfx_prompt or args.prompt or ""
    for i, c in enumerate(clips):
        dest = os.path.join(work, f"sfx_{i:03d}.flac")
        if not (args.resume and os.path.exists(dest)):
            d = duration(cfg, c)
            wf = W.mmaudio_workflow(os.path.abspath(c).replace("\\", "/"), text, d, args.seed + i,
                                    prefix=f"aivideo/sfx_{i:03d}")
            e = comfy.wait(comfy.queue(wf), f"sfx {i + 1}/{len(clips)}")
            comfy.download(outputs_of(e, "audio")[0], dest)
        parts.append(dest)
    return concat_audio(cfg, parts, os.path.join(work, "sfx.wav"), 1.0 / fps)


def concat_audio(cfg, parts, out, overlap):
    inputs, chains = [], []
    for i, a in enumerate(parts):
        inputs += ["-i", a]
        start = f"atrim=start={overlap:.4f}," if i else ""
        chains.append(f"[{i}:a]{start}aresample=48000,asetpts=PTS-STARTPTS[a{i}]")
    graph = ";".join(chains) + ";" + "".join(f"[a{i}]" for i in range(len(parts)))
    graph += f"concat=n={len(parts)}:v=0:a=1[out]"
    run([cfg["ffmpeg"], "-y", *inputs, "-filter_complex", graph, "-map", "[out]", out])
    return out


def sfx_library(cfg, args, work, seconds):
    """Pick CC0 sound files whose names share words with the prompt and loop them."""
    lib = cfg["sfx_library"]
    files = [os.path.join(r, f) for r, _, fs in os.walk(lib) for f in fs
             if f.lower().endswith((".wav", ".mp3", ".flac", ".ogg"))] if os.path.isdir(lib) else []
    words = set(re.findall(r"[a-z]+", (args.sfx_prompt or args.prompt or "").lower())) - {
        "a", "the", "of", "and", "in", "on", "with", "at", "to"}
    scored = sorted(((len(words & set(re.findall(r"[a-z]+", os.path.basename(f).lower()))), f)
                     for f in files), reverse=True)
    picks = [f for s, f in scored if s > 0][:3]
    if not picks:
        log(f"   no matching sound in {lib} (name files like 'rain_city_ambience.wav'); skipping SFX")
        return None
    log("   using: " + ", ".join(os.path.basename(f) for f in picks))
    inputs = []
    for f in picks:
        inputs += ["-stream_loop", "-1", "-i", f]
    graph = "".join(f"[{i}:a]aresample=48000,volume=0.7[a{i}];" for i in range(len(picks)))
    graph += "".join(f"[a{i}]" for i in range(len(picks)))
    graph += f"amix=inputs={len(picks)}:normalize=0,atrim=duration={seconds:.3f}[out]"
    out = os.path.join(work, "sfx.wav")
    run([cfg["ffmpeg"], "-y", *inputs, "-filter_complex", graph, "-map", "[out]", out])
    return out


def postprocess(cfg, args, comfy, work, raw, src_fps):
    """2x upscale (Real-ESRGAN ncnn, Vulkan GPU) then RIFE to the target fps.
    Falls back to ffmpeg lanczos + motion interpolation when the tools are missing."""
    out = os.path.join(work, "video_final.mp4")
    target = args.fps
    up = args.upscale
    use_tools = not args.cpu and which(cfg["realesrgan"]) and which(cfg["rife"])
    if comfy:
        comfy.free()
    if not use_tools:
        if (up > 1 or args.interp) and not args.cpu:
            log("   RIFE/Real-ESRGAN not found - using ffmpeg fallback (lower quality)")
        vf = []
        if up > 1:
            vf.append(f"scale=iw*{up}:ih*{up}:flags=lanczos")
        if args.interp and target != src_fps:
            vf.append(f"minterpolate=fps={target}:mi_mode=mci:mc_mode=aobmc:vsbmc=1")
        cmd = [cfg["ffmpeg"], "-y", "-i", raw]
        if vf:
            cmd += ["-vf", ",".join(vf)]
        run(cmd + ["-c:v", "libx264", "-crf", "18", "-preset", "slow", "-pix_fmt", "yuv420p", out])
        return out

    d_in, d_up, d_rife = (os.path.join(work, x) for x in ("frames_in", "frames_up", "frames_rife"))
    for d in (d_in, d_up, d_rife):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
    run([cfg["ffmpeg"], "-y", "-i", raw, os.path.join(d_in, "%06d.png")])
    n_in = len(os.listdir(d_in))
    cur, scale_back = d_in, 1
    if up > 1:
        model = args.upscale_model
        native = 4 if model in ("realesrgan-x4plus", "realesrgan-x4plus-anime") else up
        log(f"   Real-ESRGAN {model} x{native} on {n_in} frames")
        exe = cfg["realesrgan"]
        run([exe, "-i", d_in, "-o", d_up, "-n", model, "-s", str(native), "-f", "png",
             "-m", os.path.join(os.path.dirname(exe), "models")])
        cur, scale_back = d_up, native / up
    if args.interp and target != src_fps:
        n_out = round(n_in * target / src_fps)
        log(f"   RIFE {args.rife_model}: {n_in} -> {n_out} frames ({src_fps} -> {target} fps)")
        exe = cfg["rife"]
        run([exe, "-i", cur, "-o", d_rife, "-m", os.path.join(os.path.dirname(exe), args.rife_model),
             "-n", str(n_out), "-f", "%08d.png"])
        cur, fps = d_rife, target
    else:
        fps = src_fps
    pattern = "%08d.png" if cur == d_rife else "%06d.png"
    vf = "scale=trunc(iw/{0}/2)*2:trunc(ih/{0}/2)*2:flags=lanczos".format(scale_back)
    run([cfg["ffmpeg"], "-y", "-framerate", str(fps), "-i", os.path.join(cur, pattern), "-vf", vf,
         "-c:v", "libx264", "-crf", "18", "-preset", "slow", "-pix_fmt", "yuv420p", out])
    if not args.keep:
        for d in (d_in, d_up, d_rife):
            shutil.rmtree(d, ignore_errors=True)
    return out


def mix_and_mux(cfg, args, video, voice, sfx, out):
    D = duration(cfg, video)
    cmd = [cfg["ffmpeg"], "-y", "-i", video]
    graph, idx = [], 1
    vo = sx = None
    if voice:
        cmd += ["-i", voice]
        graph.append(f"[{idx}:a]aresample=48000,adelay=300:all=1,apad,atrim=duration={D:.3f}[vo]")
        vo, idx = "[vo]", idx + 1
    if sfx:
        cmd += ["-i", sfx]
        gain = 0.45 if voice else 1.0
        graph.append(f"[{idx}:a]aresample=48000,apad,atrim=duration={D:.3f},volume={gain}[sx]")
        sx = "[sx]"
    if vo and sx:
        # duck the sound effects while the narrator speaks
        graph.append("[vo]asplit=2[vo1][vo2]")
        graph.append("[sx][vo1]sidechaincompress=threshold=0.03:ratio=8:attack=15:release=350[duck]")
        graph.append("[duck][vo2]amix=inputs=2:normalize=0:duration=first[mix]")
        last = "[mix]"
    else:
        last = vo or sx
    if last:
        graph.append(f"{last}loudnorm=I=-14:TP=-1.5:LRA=11,atrim=duration={D:.3f}[aout]")
        cmd += ["-filter_complex", ";".join(graph), "-map", "0:v", "-map", "[aout]",
                "-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-map", "0:v"]
    run(cmd + ["-c:v", "copy", "-movflags", "+faststart", out])
    return out


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prompt", help="what happens in the video (English works best for Wan)")
    ap.add_argument("--prompt-file", help="one prompt per line = one per 5 s clip (story beats)")
    ap.add_argument("--negative", default=W.NEGATIVE)
    ap.add_argument("--image", help="reference/start image (I2V + character/product consistency)")
    ap.add_argument("--seconds", type=float, default=5)
    ap.add_argument("--ratio", choices=["16:9", "9:16"], default="16:9")
    ap.add_argument("--res", type=int, choices=[480, 720], default=480)
    ap.add_argument("--mode", choices=["fast", "quality"], default="fast")
    ap.add_argument("--turbo", action="store_true", help="fast mode: FastWan 4-step LoRA (experimental)")
    ap.add_argument("--fp8", action="store_true", help="fast mode: store 5B weights in fp8 (less VRAM)")
    ap.add_argument("--anchor", action="store_true",
                    help="quality mode: pad every clip with the reference image (experimental anti-drift)")
    ap.add_argument("--no-colormatch", action="store_true")
    ap.add_argument("--voiceover", help="text file with the narration (Hindi or English)")
    ap.add_argument("--lang", choices=["auto", "hi", "en"], default="auto")
    ap.add_argument("--speaker", help="Indic Parler voice, e.g. Rohit, Divya (hi) / Thoma, Mary (en)")
    ap.add_argument("--sfx", choices=["mmaudio", "library", "none"], default="mmaudio",
                    help="mmaudio = AI sound effects (NON-COMMERCIAL weights); library = your CC0 files")
    ap.add_argument("--sfx-prompt", help="describe the sounds, e.g. 'rain, distant traffic'")
    ap.add_argument("--fps", type=int, default=30, help="final frame rate (24 or 30)")
    ap.add_argument("--upscale", type=int, choices=[1, 2], default=2)
    ap.add_argument("--upscale-model", default="realesrgan-x4plus",
                    choices=["realesrgan-x4plus", "realesrgan-x4plus-anime", "realesr-animevideov3"])
    ap.add_argument("--rife-model", default="rife-v4.6")
    ap.add_argument("--no-interp", dest="interp", action="store_false")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--cpu", action="store_true", help="CPU-only fallback (very slow, warns first)")
    ap.add_argument("--yes", action="store_true", help="skip the CPU confirmation")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--name", default=time.strftime("video_%Y%m%d_%H%M%S"))
    ap.add_argument("--resume", action="store_true", help="reuse finished clips in the work folder of --name")
    ap.add_argument("--keep", action="store_true", help="keep frame folders")
    ap.add_argument("--selftest", action="store_true",
                    help="test ffmpeg/RIFE/ESRGAN/audio steps with synthetic clips (no Wan models)")
    args = ap.parse_args()

    cfg = load_config()
    if args.selftest:
        args.prompt = args.prompt or "selftest rain city"
        args.name = "selftest"
        args.sfx = "none" if args.sfx == "mmaudio" else args.sfx
        args.seconds = min(args.seconds, 12)
    for tool in ("ffmpeg", "ffprobe"):
        if not which(cfg[tool]):
            raise SystemExit(f"{tool} not found. Run install.ps1 or install ffmpeg (winget install Gyan.FFmpeg).")
    if args.mode == "quality" and args.turbo:
        raise SystemExit("--turbo only applies to fast mode (quality mode is already 4-step).")

    work = os.path.join(cfg["work_dir"], args.name)
    os.makedirs(work, exist_ok=True)
    os.makedirs(cfg["output_dir"], exist_ok=True)
    out = os.path.join(cfg["output_dir"], args.name + ".mp4")

    comfy = None if args.selftest else ensure_server(cfg, args)

    voice = None
    if args.voiceover:
        with Stage("voiceover (Indic Parler-TTS)"):
            voice = make_voice(cfg, args, work, comfy)
            vlen = duration(cfg, voice)
            log(f"   narration is {vlen:.1f}s")
            if vlen + 0.8 > args.seconds:
                args.seconds = math.ceil(vlen + 0.8)
                log(f"   video lengthened to {args.seconds}s so the narration fits")

    p, n = plan(args)
    lo, hi = (EST_CPU_MIN if args.cpu else EST_GPU_MIN)[est_key(args)]
    log(f"Plan: {n} clip(s) x {p['frames']} frames @ {p['fps']} fps, {p['w']}x{p['h']}, "
        f"~{args.seconds}s. Estimated generation: {lo * n:.0f}-{hi * n:.0f} min.")
    if args.cpu:
        cpu_gate(args, n)

    clips = generate_clips(cfg, args, comfy, work, p, n)

    with Stage("join clips"):
        raw = concat_clips(cfg, clips, os.path.join(work, "raw.mp4"), p["fps"], args.seconds)

    sfx = None
    if args.sfx == "mmaudio":
        with Stage("sound effects (MMAudio)"):
            sfx = sfx_mmaudio(cfg, args, comfy, work, clips, p["fps"])
    elif args.sfx == "library":
        with Stage("sound effects (library)"):
            sfx = sfx_library(cfg, args, work, args.seconds)

    with Stage("upscale + interpolate"):
        final_video = postprocess(cfg, args, comfy, work, raw, p["fps"])

    with Stage("mix audio + export"):
        mix_and_mux(cfg, args, final_video, voice, sfx, out)

    info = run([cfg["ffprobe"], "-v", "error", "-select_streams", "v:0", "-show_entries",
                "stream=width,height,r_frame_rate", "-of", "csv=p=0", out]).strip()
    TIMINGS["total"] = round(time.time() - T0, 1)
    with open(os.path.join(cfg["output_dir"], args.name + "_report.json"), "w") as f:
        json.dump({"args": vars(args), "clips": n, "video": info, "timings_s": TIMINGS}, f, indent=2)
    log(f"DONE -> {out}  ({info}, {duration(cfg, out):.1f}s, total {TIMINGS['total'] / 60:.1f} min)")


if __name__ == "__main__":
    main()
