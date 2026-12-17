#!/usr/bin/env python3
"""
Hindi / English voiceover with AI4Bharat Indic Parler-TTS (Apache-2.0).
Runs in its own Python env (tts_env) because parler-tts pins an older
transformers version than ComfyUI uses.

  tts_env\\Scripts\\python.exe tts_indic.py --text-file script.txt --out voice.wav
  options: --lang auto|hi|en  --speaker Rohit|Divya|Thoma|Mary  --style "..."  --device cuda|cpu

Long scripts are split into sentences (Parler gets unstable past ~30 words),
voiced one by one with the same speaker description, and joined with short pauses.
"""
import argparse
import re

import numpy as np
import soundfile as sf
import torch
from parler_tts import ParlerTTSForConditionalGeneration
from transformers import AutoTokenizer

MODEL = "ai4bharat/indic-parler-tts"
DEFAULT_SPEAKER = {"hi": "Rohit", "en": "Thoma"}
STYLE = ("{name}'s voice is clear and confident, delivered at a moderate pace with a slightly "
         "expressive tone. The recording is of very high quality, with the speaker's voice "
         "sounding clear and very close up, with no background noise.")


def detect_lang(text):
    deva = len(re.findall(r"[\u0900-\u097F]", text))
    return "hi" if deva > len(text) * 0.2 else "en"


def split_sentences(text, max_words=28):
    parts = [s.strip() for s in re.split(r"(?<=[\.\?\!\u0964\u0965])\s+|\n+", text) if s.strip()]
    out = []
    for s in parts:  # break very long sentences at commas
        words = s.split()
        while len(words) > max_words:
            cut = max_words
            for j in range(max_words, max_words // 2, -1):
                if words[j - 1].endswith((",", ";", ":")):
                    cut = j
                    break
            out.append(" ".join(words[:cut]))
            words = words[cut:]
        if words:
            out.append(" ".join(words))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--text-file", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--lang", default="auto", choices=["auto", "hi", "en"])
    ap.add_argument("--speaker")
    ap.add_argument("--style", help="custom voice description (overrides the default)")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--pause", type=float, default=0.25, help="seconds of silence between sentences")
    a = ap.parse_args()

    with open(a.text_file, encoding="utf-8-sig") as f:
        text = f.read().strip()
    lang = detect_lang(text) if a.lang == "auto" else a.lang
    speaker = a.speaker or DEFAULT_SPEAKER[lang]
    desc = a.style or STYLE.format(name=speaker)
    device = a.device if (a.device == "cpu" or torch.cuda.is_available()) else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    print(f"TTS: lang={lang} speaker={speaker} device={device}")

    model = ParlerTTSForConditionalGeneration.from_pretrained(MODEL, torch_dtype=dtype).to(device)
    tok = AutoTokenizer.from_pretrained(MODEL)
    desc_tok = AutoTokenizer.from_pretrained(model.config.text_encoder._name_or_path)
    sr = model.config.sampling_rate
    d = desc_tok(desc, return_tensors="pt").to(device)

    chunks = []
    sentences = split_sentences(text)
    for i, s in enumerate(sentences, 1):
        print(f"  [{i}/{len(sentences)}] {s[:70]}")
        p = tok(s, return_tensors="pt").to(device)
        torch.manual_seed(1234)  # same seed -> same voice character for every sentence
        with torch.inference_mode():
            g = model.generate(input_ids=d.input_ids, attention_mask=d.attention_mask,
                               prompt_input_ids=p.input_ids, prompt_attention_mask=p.attention_mask)
        audio = g.to(torch.float32).cpu().numpy().squeeze()
        # trim leading/trailing near-silence so pauses stay even
        nz = np.where(np.abs(audio) > 0.01)[0]
        if len(nz):
            audio = audio[max(0, nz[0] - int(0.05 * sr)): nz[-1] + int(0.1 * sr)]
        chunks += [audio, np.zeros(int(a.pause * sr), dtype=np.float32)]
    wav = np.concatenate(chunks) if chunks else np.zeros(sr, dtype=np.float32)
    peak = float(np.max(np.abs(wav))) or 1.0
    sf.write(a.out, (wav / peak * 0.9).astype(np.float32), sr)
    print(f"saved {a.out} ({len(wav) / sr:.1f}s)")


if __name__ == "__main__":
    main()
