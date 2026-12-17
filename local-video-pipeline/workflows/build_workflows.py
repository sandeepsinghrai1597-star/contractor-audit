"""
Builds the ComfyUI workflows (API format) used by make_video.py.

Run directly to (re)write the JSON files next to this script:
    python build_workflows.py

Every node name and input below was checked against the source of
ComfyUI v0.49, ComfyUI-GGUF, ComfyUI-VideoHelperSuite, ComfyUI-KJNodes and
ComfyUI-MMAudio (December 2026).

"API format" = {node_id: {"class_type": ..., "inputs": {...}}}. A link to
another node's output is written as [node_id, output_index].
You can drag these JSON files onto the ComfyUI canvas to open them.
"""
import json
import os

# ---------------------------------------------------------------- model files
M = {
    # fast mode (Wan 2.2 TI2V 5B)
    "fast_unet": "wan2.2_ti2v_5B_fp16.safetensors",
    "fast_vae": "wan2.2_vae.safetensors",
    # optional --turbo: FastWan (FastVideo, Apache-2.0) 3-step DMD distill, as a LoRA
    "fast_turbo_lora": "Wan2_2_5B_FastWanFullAttn_lora_rank_128_bf16.safetensors",
    # quality mode (Wan 2.2 I2V A14B, GGUF + 4-step lightx2v LoRAs)
    "q_high": "Wan2.2-I2V-A14B-HighNoise-Q4_K_M.gguf",
    "q_low": "Wan2.2-I2V-A14B-LowNoise-Q4_K_M.gguf",
    "q_lora_high": "wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors",
    "q_lora_low": "wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors",
    "q_vae": "wan_2.1_vae.safetensors",
    # shared text encoder (runs on CPU)
    "umt5": "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
    # MMAudio (sound effects)
    "mma_model": "mmaudio_large_44k_v2_fp16.safetensors",
    "mma_vae": "mmaudio_vae_44k_fp16.safetensors",
    "mma_sync": "mmaudio_synchformer_fp16.safetensors",
    "mma_clip": "apple_DFN5B-CLIP-ViT-H-14-384_fp16.safetensors",
}

NEGATIVE = (
    "blurry, low quality, worst quality, jpeg artifacts, distorted face, deformed hands, "
    "extra fingers, flicker, static frame, watermark, text, subtitles, overexposed, "
    "morphing, duplicate subject"
)

# ---------------------------------------------------------------- presets
# width/height must be multiples of 32 for the 5B (Wan 2.2 VAE), 16 for 14B.
PRESETS = {
    # mode, res -> landscape (w, h), frames, fps, steps
    ("fast", 480): dict(w=832, h=480, frames=121, fps=24, steps=20, cfg=5.0, shift=8.0),
    ("fast", 720): dict(w=1280, h=704, frames=121, fps=24, steps=20, cfg=5.0, shift=8.0),
    ("quality", 480): dict(w=832, h=480, frames=81, fps=16, steps=4, cfg=1.0, shift=5.0),
    ("quality", 720): dict(w=1280, h=720, frames=81, fps=16, steps=4, cfg=1.0, shift=5.0),
}


def preset(mode, res, ratio):
    p = dict(PRESETS[(mode, res)])
    if ratio == "9:16":
        p["w"], p["h"] = p["h"], p["w"]
    return p


def _video_out(images, prefix, fps):
    return {
        "class_type": "VHS_VideoCombine",
        "inputs": {
            "images": images, "frame_rate": fps, "loop_count": 0,
            "filename_prefix": prefix, "format": "video/h264-mp4",
            "pingpong": False, "save_output": True,
            "pix_fmt": "yuv420p", "crf": 14, "save_metadata": True,
            "trim_to_audio": False,
        },
    }


def _last_frame(images, prefix):
    return {
        "L1": {"class_type": "ImageFromBatch",
               "inputs": {"image": images, "batch_index": -1, "length": 1}},
        "L2": {"class_type": "SaveImage",
               "inputs": {"images": ["L1", 0], "filename_prefix": prefix + "_last"}},
    }


def _color_match(images, ref_node):
    """KJNodes ColorMatch: pulls each clip's colours back toward the reference
    image so long chains do not drift warmer/darker clip after clip."""
    return {"class_type": "ColorMatch",
            "inputs": {"image_ref": [ref_node, 0], "image_target": images,
                       "method": "mkl", "strength": 0.6, "multithread": True}}


# ---------------------------------------------------------------- fast (5B)
def fast_workflow(prompt, negative=NEGATIVE, mode_res=480, ratio="16:9", seed=1,
                  start_image=None, ref_image=None, frames=None, prefix="clip",
                  fp8=False, text_on_cpu=True, turbo=False):
    """Wan 2.2 TI2V-5B. Text-to-video when start_image is None, otherwise
    image-to-video. frames=1 turns it into a text-to-image keyframe maker.
    turbo=True adds the FastWan distill LoRA: 4 steps, cfg 1 (~5-8x faster,
    slightly less detail; EXPERIMENTAL settings, tune if results look off)."""
    p = preset("fast", mode_res, ratio)
    if turbo:
        p.update(steps=4, cfg=1.0, shift=5.0)
    n = frames or p["frames"]
    wf = {
        "1": {"class_type": "UNETLoader", "inputs": {
            "unet_name": M["fast_unet"],
            "weight_dtype": "fp8_e4m3fn" if fp8 else "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {
            "clip_name": M["umt5"], "type": "wan",
            "device": "cpu" if text_on_cpu else "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": M["fast_vae"]}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["2", 0]}},
        "6": {"class_type": "ModelSamplingSD3", "inputs": {"shift": p["shift"], "model": ["1", 0]}},
        "7": {"class_type": "Wan22ImageToVideoLatent", "inputs": {
            "vae": ["3", 0], "width": p["w"], "height": p["h"],
            "length": n, "batch_size": 1}},
        "8": {"class_type": "KSampler", "inputs": {
            "seed": seed, "steps": p["steps"], "cfg": p["cfg"],
            "sampler_name": "uni_pc", "scheduler": "simple", "denoise": 1.0,
            "model": ["6", 0], "positive": ["4", 0], "negative": ["5", 0],
            "latent_image": ["7", 0]}},
        "9": {"class_type": "VAEDecodeTiled", "inputs": {
            "samples": ["8", 0], "vae": ["3", 0], "tile_size": 512, "overlap": 64,
            "temporal_size": 64, "temporal_overlap": 8}},
    }
    if turbo:
        wf["30"] = {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["1", 0], "lora_name": M["fast_turbo_lora"], "strength_model": 1.0}}
        wf["6"]["inputs"]["model"] = ["30", 0]
        wf["8"]["inputs"]["sampler_name"] = "euler"
    if start_image:
        wf["20"] = {"class_type": "LoadImage", "inputs": {"image": start_image}}
        wf["7"]["inputs"]["start_image"] = ["20", 0]
    frames_out = ["9", 0]
    if ref_image:
        wf["21"] = {"class_type": "LoadImage", "inputs": {"image": ref_image}}
        wf["22"] = _color_match(frames_out, "21")
        frames_out = ["22", 0]
    if n == 1:  # keyframe (text-to-image)
        wf["10"] = {"class_type": "SaveImage", "inputs": {"images": frames_out, "filename_prefix": prefix}}
        return wf
    wf["10"] = _video_out(frames_out, prefix, p["fps"])
    wf.update(_last_frame(frames_out, prefix))
    return wf


# ---------------------------------------------------------------- quality (14B GGUF)
def _quality_models(wf):
    wf.update({
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": M["q_high"]}},
        "2": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": M["q_low"]}},
        "3": {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["1", 0], "lora_name": M["q_lora_high"], "strength_model": 1.0}},
        "4": {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["2", 0], "lora_name": M["q_lora_low"], "strength_model": 1.0}},
        "5": {"class_type": "ModelSamplingSD3", "inputs": {"shift": 5.0, "model": ["3", 0]}},
        "6": {"class_type": "ModelSamplingSD3", "inputs": {"shift": 5.0, "model": ["4", 0]}},
        "7": {"class_type": "CLIPLoader", "inputs": {
            "clip_name": M["umt5"], "type": "wan", "device": "cpu"}},
        "8": {"class_type": "VAELoader", "inputs": {"vae_name": M["q_vae"]}},
    })


def _quality_segment(wf, tag, pos, neg, start_img, p, seed, ref_pad=None):
    """One 81-frame 14B I2V segment: high-noise expert for steps 0-2,
    low-noise expert for steps 2-4 (the 4-step lightx2v recipe)."""
    i2v = {"class_type": "WanImageToVideo", "inputs": {
        "positive": pos, "negative": neg, "vae": ["8", 0],
        "width": p["w"], "height": p["h"], "length": p["frames"], "batch_size": 1,
        "start_image": start_img}}
    if ref_pad:
        i2v["inputs"]["ref_pad_image"] = ref_pad
    wf[f"{tag}i"] = i2v
    common = dict(steps=p["steps"], cfg=p["cfg"], sampler_name="euler", scheduler="simple",
                  noise_seed=seed)
    wf[f"{tag}h"] = {"class_type": "KSamplerAdvanced", "inputs": dict(
        common, model=["5", 0], add_noise="enable",
        positive=[f"{tag}i", 0], negative=[f"{tag}i", 1], latent_image=[f"{tag}i", 2],
        start_at_step=0, end_at_step=p["steps"] // 2, return_with_leftover_noise="enable")}
    wf[f"{tag}l"] = {"class_type": "KSamplerAdvanced", "inputs": dict(
        common, model=["6", 0], add_noise="disable",
        positive=[f"{tag}i", 0], negative=[f"{tag}i", 1], latent_image=[f"{tag}h", 0],
        start_at_step=p["steps"] // 2, end_at_step=10000, return_with_leftover_noise="disable")}
    wf[f"{tag}d"] = {"class_type": "VAEDecodeTiled", "inputs": {
        "samples": [f"{tag}l", 0], "vae": ["8", 0], "tile_size": 512, "overlap": 64,
        "temporal_size": 64, "temporal_overlap": 8}}
    return [f"{tag}d", 0]


def quality_workflow(prompt, start_image, negative=NEGATIVE, mode_res=480, ratio="16:9",
                     seed=1, ref_image=None, anchor=False, prefix="clip"):
    """Wan 2.2 I2V-A14B (Q4_K_M GGUF) + lightx2v 4-step LoRAs. Needs a start image."""
    p = preset("quality", mode_res, ratio)
    wf = {}
    _quality_models(wf)
    wf["9"] = {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["7", 0]}}
    wf["10"] = {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["7", 0]}}
    wf["11"] = {"class_type": "LoadImage", "inputs": {"image": start_image}}
    ref_pad = None
    if ref_image:
        wf["12"] = {"class_type": "LoadImage", "inputs": {"image": ref_image}}
        if anchor:
            ref_pad = ["12", 0]
    frames = _quality_segment(wf, "s", ["9", 0], ["10", 0], ["11", 0], p, seed, ref_pad)
    if ref_image:
        wf["13"] = _color_match(frames, "12")
        frames = ["13", 0]
    wf["20"] = _video_out(frames, prefix, p["fps"])
    wf.update(_last_frame(frames, prefix))
    return wf


def long_chainer_workflow(prompts, start_image, negative=NEGATIVE, mode_res=480,
                          ratio="16:9", seed=1, prefix="long"):
    """All-in-one graph for the ComfyUI canvas: N quality segments chained,
    segment k+1 starts on the last frame of segment k (colour-matched to the
    first image to limit drift). 6 segments = ~30 s. make_video.py does the
    same thing clip by clip (resumable), which is safer for long runs."""
    p = preset("quality", mode_res, ratio)
    wf = {}
    _quality_models(wf)
    wf["10"] = {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["7", 0]}}
    wf["11"] = {"class_type": "LoadImage", "inputs": {"image": start_image}}
    start = ["11", 0]
    acc = None
    for k, text in enumerate(prompts):
        tag = f"g{k}_"
        wf[f"{tag}p"] = {"class_type": "CLIPTextEncode", "inputs": {"text": text, "clip": ["7", 0]}}
        frames = _quality_segment(wf, tag, [f"{tag}p", 0], ["10", 0], start, p, seed + k)
        wf[f"{tag}c"] = _color_match(frames, "11")
        frames = [f"{tag}c", 0]
        wf[f"{tag}last"] = {"class_type": "ImageFromBatch",
                            "inputs": {"image": frames, "batch_index": -1, "length": 1}}
        start = [f"{tag}last", 0]
        if acc is None:
            acc = frames
        else:
            # drop the first frame: it duplicates the previous segment's last frame
            wf[f"{tag}trim"] = {"class_type": "ImageFromBatch", "inputs": {
                "image": frames, "batch_index": 1, "length": p["frames"] - 1}}
            wf[f"{tag}cat"] = {"class_type": "ImageBatch",
                               "inputs": {"image1": acc, "image2": [f"{tag}trim", 0]}}
            acc = [f"{tag}cat", 0]
    wf["out"] = _video_out(acc, prefix, p["fps"])
    return wf


# ---------------------------------------------------------------- sound effects
def mmaudio_workflow(video_path, prompt, seconds, seed=1, negative="speech, talking, music, voice",
                     prefix="sfx"):
    """MMAudio video-to-audio. Reads the clip from disk (same PC as ComfyUI)."""
    return {
        "1": {"class_type": "VHS_LoadVideoPath", "inputs": {
            "video": video_path, "force_rate": 0, "custom_width": 0, "custom_height": 0,
            "frame_load_cap": 0, "skip_first_frames": 0, "select_every_nth": 1}},
        "2": {"class_type": "MMAudioModelLoader", "inputs": {
            "mmaudio_model": M["mma_model"], "base_precision": "fp16"}},
        "3": {"class_type": "MMAudioFeatureUtilsLoader", "inputs": {
            "vae_model": M["mma_vae"], "synchformer_model": M["mma_sync"],
            "clip_model": M["mma_clip"], "mode": "44k", "precision": "fp16"}},
        "4": {"class_type": "MMAudioSampler", "inputs": {
            "mmaudio_model": ["2", 0], "feature_utils": ["3", 0], "duration": float(seconds),
            "steps": 25, "cfg": 4.5, "seed": seed, "prompt": prompt,
            "negative_prompt": negative, "mask_away_clip": False, "force_offload": True,
            "images": ["1", 0]}},
        "5": {"class_type": "SaveAudio", "inputs": {"audio": ["4", 0], "filename_prefix": prefix}},
    }


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    demo = "A golden retriever runs across a sunlit beach toward the camera, cinematic, shallow depth of field"
    files = {
        "fast_t2v.json": fast_workflow(demo, mode_res=480, ratio="16:9", prefix="fast_t2v"),
        "quality_i2v.json": quality_workflow(demo, "example.png", mode_res=480, ratio="16:9",
                                             prefix="quality_i2v"),
        "long_chainer.json": long_chainer_workflow(
            [demo,
             "The dog slows down and sniffs the wet sand, waves rolling in behind",
             "The dog picks up a stick and trots along the shoreline",
             "The dog shakes water off its fur in slow motion, droplets sparkling",
             "The dog sits and looks at the sunset, tail wagging",
             "Camera slowly pulls back to a wide shot of the beach at golden hour"],
            "example.png", prefix="long_chain"),
        "sfx_mmaudio.json": mmaudio_workflow("C:/AIVideo/work/clip_000.mp4",
                                             "waves, dog paws on sand, gentle wind", 5.0),
    }
    for name, wf in files.items():
        with open(os.path.join(here, name), "w", encoding="utf-8") as f:
            json.dump(wf, f, indent=2, ensure_ascii=False)
        print("wrote", name, f"({len(wf)} nodes)")
