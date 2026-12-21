# -*- coding: utf-8 -*-
"""Builds a small synthetic test set with macOS `say` (no download needed).

English is spoken both by a native voice and by a Chinese voice (accented English),
with mid-sentence pauses inserted ("|" in the script) to imitate the hesitations of
real dictation, which is exactly where phrase-by-phrase segmentation hurts.

    .venv/bin/python bench/make_testset.py      # -> bench/data/*.wav + refs.tsv

Your own recordings (config.SAVE_RECORDINGS = True) can be added to refs.tsv too.
"""
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data")

PAUSE = "[[slnc 700]]"

ENGLISH = [
    "My English level cannot reach | a score of eight, | but I try to make it better.",
    "Could you please help me | arrange the information and logic | inside this one, so it is much easier | and also professional.",
    "If a machine could make anything instantly, | it would change our lives.",
    "On the positive side, | it can save an enormous amount of time.",
    "People do not need to do | a lot of repetitive work | in industrial or other fields.",
    "However, I believe the biggest problem | is that people will not get the chance | to study and get familiar with anything.",
    "The journey is often | more valuable | than the result itself.",
    "Nowadays, students do not want to | spend time figuring out | how things work.",
    "That is an example of this part of the question. | Thank you | for helping me refine this.",
    "Doctors can also use machines | to diagnose diseases more accurately.",
]
CHINESE = [
    "那这个图是什么意思呢？",
    "我怎么进入第二天啊，| 第一天已经完事了。",
    "这句话看起来 | 不像是人说出来的话。",
    "是否值得专业人士信任，| 这个还需要再讨论一下。",
]
MIXED = [
    "今天我们 review 一下这个 PR，| 然后看看 abstract 写得怎么样。",
    "帮我把这段 email | 改得更 professional 一点。",
    "这个 function 的 performance | 有点问题，你帮我 debug 一下。",
]

VOICES_EN = {"native": "Samantha", "accent": "Tingting"}
VOICE_ZH = "Tingting"


def synth(text, voice, path):
    aiff = path[:-4] + ".aiff"
    subprocess.run(["say", "-v", voice, "-o", aiff, text.replace("|", PAUSE)], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", aiff, path],
                   check=True)
    os.remove(aiff)


def main():
    os.makedirs(OUT, exist_ok=True)
    rows = []
    for i, t in enumerate(ENGLISH):
        for tag, voice in VOICES_EN.items():
            name = f"en_{tag}_{i:02d}.wav"
            synth(t, voice, os.path.join(OUT, name))
            rows.append((name, "en", t.replace("| ", "").replace("|", "")))
    for kind, items in (("zh", CHINESE), ("mix", MIXED)):
        for i, t in enumerate(items):
            name = f"{kind}_{i:02d}.wav"
            synth(t, VOICE_ZH, os.path.join(OUT, name))
            rows.append((name, kind, t.replace("| ", "").replace("|", "")))
    with open(os.path.join(OUT, "refs.tsv"), "w", encoding="utf-8") as f:
        for r in rows:
            f.write("\t".join(r) + "\n")
    print(f"wrote {len(rows)} clips to {OUT}")


if __name__ == "__main__":
    main()
