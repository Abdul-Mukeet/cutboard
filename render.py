"""
The timeline format, its validation, and turning it into an ffmpeg command.

A project's timeline is JSON like:
    {"version": 1, "clips": [
        {"id": "c1", "type": "video", "track": "V1", "assetId": 3,
         "start": 0, "in": 2.5, "dur": 4, "volume": 1, "fadeIn": 0.5, "fadeOut": 0},
        {"id": "c2", "type": "text", "track": "T", "start": 1, "dur": 3,
         "text": "Hello", "color": "#ffffff", "size": 0.08, "x": 0.5, "y": 0.8,
         "fadeIn": 0.3, "fadeOut": 0.3}
    ]}

PREVIEW/EXPORT PARITY: static/js/model.js and static/js/preview.js use exactly the
same rules as this file (frame size, how a picture is fitted, overlay position and
scale, fade curves, text size and outline), so the MP4 looks like the preview.
"""

import math
import os
import re
import shutil
import subprocess
import time

WIDTH, HEIGHT, FPS = 1280, 720, 30
MIN_DURATION = 0.1
MAX_PROJECT_SECONDS = 60 * 60
MAX_CLIPS = 300
MAX_TEXT = 200

# Which clip types each track accepts, and the order tracks are drawn in
TRACKS = {
    "T": {"text"},
    "V2": {"video", "image"},
    "V1": {"video", "image"},
    "A1": {"audio"},
    "A2": {"audio"},
}
DRAW_ORDER = ["V1", "V2"]          # text (T) is drawn last, on top

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


# ---------------------------------------------------------------- validation

def number(clip, key, low, high, default=None):
    """Read a number from a clip, clamped to [low, high]."""
    value = clip.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        if default is None:
            raise ValueError(f"Clip value '{key}' must be a number.")
        value = default
    return round(min(max(float(value), low), high), 3)


def normalize_timeline(raw, assets):
    """
    Check a timeline sent by the browser and return a clean copy.
    `assets` maps asset id -> asset row (only the user's own assets).
    Raises ValueError with a readable message if something is wrong.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("clips"), list):
        raise ValueError("The timeline is not in the right format.")
    if len(raw["clips"]) > MAX_CLIPS:
        raise ValueError(f"A project can have at most {MAX_CLIPS} clips.")

    clips, seen_ids = [], set()
    for item in raw["clips"]:
        if not isinstance(item, dict):
            raise ValueError("The timeline is not in the right format.")
        clip_id = str(item.get("id", ""))
        if not ID_RE.match(clip_id) or clip_id in seen_ids:
            raise ValueError("Every clip needs its own id.")
        seen_ids.add(clip_id)

        kind, track = item.get("type"), item.get("track")
        if track not in TRACKS or kind not in TRACKS[track]:
            raise ValueError(f"A {kind} clip can't go on track {track}.")

        clip = {
            "id": clip_id,
            "type": kind,
            "track": track,
            "start": number(item, "start", 0, MAX_PROJECT_SECONDS),
            "dur": number(item, "dur", MIN_DURATION, MAX_PROJECT_SECONDS),
        }

        if kind in ("video", "audio", "image"):
            asset = assets.get(item.get("assetId")) if isinstance(item.get("assetId"), int) else None
            if asset is None or asset["kind"] != kind:
                raise ValueError("A clip uses media that is missing from your library.")
            clip["assetId"] = asset["id"]

        if kind in ("video", "audio"):
            length = asset["duration"]
            clip["in"] = number(item, "in", 0, max(0.0, length - MIN_DURATION), 0)
            clip["dur"] = round(min(clip["dur"], length - clip["in"]), 3)
            if clip["dur"] < MIN_DURATION:
                raise ValueError("A clip is shorter than the minimum length.")
            clip["volume"] = number(item, "volume", 0, 1, 1)

        if (kind in ("video", "image") and track == "V2") or kind == "text":
            clip["x"] = number(item, "x", 0, 1, 0.5)
            clip["y"] = number(item, "y", 0, 1, 0.5)
        if kind in ("video", "image") and track == "V2":
            clip["scale"] = number(item, "scale", 0.1, 1, 0.4)

        if kind == "text":
            text = " ".join(str(item.get("text", "")).split())[:MAX_TEXT]
            clip["text"] = text or "Title"
            color = str(item.get("color", "#ffffff"))
            clip["color"] = color.lower() if COLOR_RE.match(color) else "#ffffff"
            clip["size"] = number(item, "size", 0.02, 0.3, 0.08)

        fade_in = number(item, "fadeIn", 0, clip["dur"], 0)
        fade_out = number(item, "fadeOut", 0, clip["dur"], 0)
        if fade_in + fade_out > clip["dur"]:
            ratio = clip["dur"] / (fade_in + fade_out)
            fade_in, fade_out = round(fade_in * ratio, 3), round(fade_out * ratio, 3)
        clip["fadeIn"], clip["fadeOut"] = fade_in, fade_out

        clips.append(clip)

    if timeline_duration({"clips": clips}) > MAX_PROJECT_SECONDS:
        raise ValueError("Projects can be at most one hour long.")
    return {"version": 1, "clips": clips}


def timeline_duration(timeline):
    return max((c["start"] + c["dur"] for c in timeline["clips"]), default=0.0)


# ---------------------------------------------------------------- export

def f(value):
    """Format a number for ffmpeg."""
    return f"{value:.3f}"


def even(value):
    """Round to the nearest even number (video sizes must be even)."""
    return max(2, int(round(value / 2)) * 2)


def overlay_width(scale):
    """Width of a V2 (picture-in-picture) clip. Same formula as preview.js."""
    return even(scale * WIDTH)


def alpha_expression(start, end, fade_in, fade_out):
    """drawtext alpha: linear fade in and out, same as fadeFactor() in model.js."""
    parts = []
    if fade_in > 0:
        parts.append(f"(t-{f(start)})/{f(fade_in)}")
    if fade_out > 0:
        parts.append(f"({f(end)}-t)/{f(fade_out)}")
    if not parts:
        return "1"
    expr = parts[0] if len(parts) == 1 else f"min({parts[0]},{parts[1]})"
    return f"max(0,min(1,{expr}))"


def build_export(timeline, assets, media_dir, job_dir, font_path, output_path):
    """
    Write the ffmpeg filter graph (and title text files) into job_dir and return
    (ffmpeg arguments, total duration). Nothing goes through a shell, and user
    text is written to files, so titles never need escaping.
    """
    clips = timeline["clips"]
    total = timeline_duration(timeline)
    if total <= 0:
        raise ValueError("The timeline is empty. Add some clips first.")

    inputs, graph, audio_labels = [], [], []
    input_count = 0

    def add_input(args):
        nonlocal input_count
        inputs.extend(args)
        input_count += 1
        return input_count - 1

    # A black background as long as the whole project
    graph.append(f"color=c=black:s={WIDTH}x{HEIGHT}:r={FPS}:d={f(total)},format=yuv420p[base]")
    last = "base"

    def audio_chain(index, clip):
        label = f"a{len(audio_labels)}"
        chain = (f"[{index}:a]asetpts=PTS-STARTPTS,aresample=48000,"
                 f"aformat=sample_fmts=fltp:channel_layouts=stereo,atrim=duration={f(clip['dur'])},"
                 f"volume={clip['volume']:.3f}")
        if clip["fadeIn"] > 0:
            chain += f",afade=t=in:st=0:d={f(clip['fadeIn'])}"
        if clip["fadeOut"] > 0:
            chain += f",afade=t=out:st={f(clip['dur'] - clip['fadeOut'])}:d={f(clip['fadeOut'])}"
        delay_ms = int(round(clip["start"] * 1000))
        chain += f",adelay=delays={delay_ms}:all=1,apad=whole_dur={f(total)},atrim=0:{f(total)}[{label}]"
        graph.append(chain)
        audio_labels.append(label)

    # ---- pictures: V1 first, then V2 on top, each in start order
    visual = [c for c in clips if c["type"] in ("video", "image")]
    visual.sort(key=lambda c: (DRAW_ORDER.index(c["track"]), c["start"]))
    for number_, clip in enumerate(visual):
        asset = assets[clip["assetId"]]
        path = os.path.join(media_dir, asset["filename"])
        start, dur = clip["start"], clip["dur"]
        if clip["type"] == "video":
            index = add_input(["-ss", f(clip["in"]), "-t", f(dur), "-i", path])
        else:
            index = add_input(["-loop", "1", "-framerate", str(FPS), "-t", f(dur), "-i", path])

        chain = f"[{index}:v]setpts=PTS-STARTPTS,fps={FPS}"
        if clip["type"] == "video":
            # Hold the last frame if the file is a hair shorter than expected
            chain += f",tpad=stop_mode=clone:stop_duration={f(dur)},trim=duration={f(dur)}"
        if clip["track"] == "V1":
            # Fit inside the frame, centred, with black bars ("contain")
            chain += (f",scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
                      f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=black")
            x, y = "0", "0"
        else:
            width = overlay_width(clip["scale"])
            chain += f",scale={width}:-2"
            x = str(int(round(clip["x"] * WIDTH - width / 2)))
            y = f"{f(clip['y'] * HEIGHT)}-overlay_h/2"
        chain += ",setsar=1,format=yuva420p"
        if clip["fadeIn"] > 0:
            chain += f",fade=t=in:st=0:d={f(clip['fadeIn'])}:alpha=1"
        if clip["fadeOut"] > 0:
            chain += f",fade=t=out:st={f(dur - clip['fadeOut'])}:d={f(clip['fadeOut'])}:alpha=1"
        chain += f",setpts=PTS+{f(start)}/TB[v{number_}]"
        graph.append(chain)
        graph.append(f"[{last}][v{number_}]overlay=x={x}:y={y}:eof_action=pass:repeatlast=0:"
                     f"enable='between(t,{f(start)},{f(start + dur)})'[b{number_}]")
        last = f"b{number_}"

        if clip["type"] == "video" and asset["has_audio"] and clip["volume"] > 0:
            audio_chain(index, clip)

    # ---- titles
    texts = sorted((c for c in clips if c["type"] == "text"), key=lambda c: c["start"])
    if texts:
        if not font_path:
            raise ValueError("No font was found for titles. Set CUTBOARD_FONT to a .ttf file.")
        shutil.copyfile(font_path, os.path.join(job_dir, "font.ttf"))
    for number_, clip in enumerate(texts):
        text_file = f"title{number_}.txt"
        with open(os.path.join(job_dir, text_file), "w", encoding="utf-8") as fh:
            fh.write(clip["text"])
        size = int(round(clip["size"] * HEIGHT))
        border = max(1, int(round(size * 0.06)))
        start, end = clip["start"], clip["start"] + clip["dur"]
        graph.append(
            f"[{last}]drawtext=fontfile=font.ttf:textfile={text_file}:expansion=none:"
            f"fontsize={size}:fontcolor=0x{clip['color'][1:]}:borderw={border}:bordercolor=black@0.6:"
            f"x={f(clip['x'] * WIDTH)}-text_w/2:y={f(clip['y'] * HEIGHT)}-text_h/2:"
            f"alpha='{alpha_expression(start, end, clip['fadeIn'], clip['fadeOut'])}':"
            f"enable='between(t,{f(start)},{f(end)})'[t{number_}]")
        last = f"t{number_}"

    # ---- sound from audio tracks
    for clip in sorted((c for c in clips if c["type"] == "audio"), key=lambda c: c["start"]):
        if clip["volume"] <= 0:
            continue
        path = os.path.join(media_dir, assets[clip["assetId"]]["filename"])
        index = add_input(["-ss", f(clip["in"]), "-t", f(clip["dur"]), "-i", path])
        audio_chain(index, clip)

    graph.append(f"[{last}]format=yuv420p[vout]")
    if not audio_labels:
        graph.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{f(total)}[aout]")
    elif len(audio_labels) == 1:
        graph.append(f"[{audio_labels[0]}]anull[aout]")
    else:
        # Every input is padded to the full length, so amix divides each by N;
        # multiplying back by N keeps the original loudness.
        joined = "".join(f"[{label}]" for label in audio_labels)
        graph.append(f"{joined}amix=inputs={len(audio_labels)}:duration=first,"
                     f"volume={len(audio_labels)}[aout]")

    graph_file = os.path.join(job_dir, "graph.txt")
    with open(graph_file, "w", encoding="utf-8") as fh:
        fh.write(";\n".join(graph))

    args = ["ffmpeg", "-hide_banner", "-y", "-nostdin", *inputs,
            "-filter_complex_script", "graph.txt",
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-t", f(total), "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats", output_path]
    return args, total


def run_export(args, total, job_dir, on_progress):
    """
    Run ffmpeg, calling on_progress(fraction) as it goes.
    Returns None on success or an error message.
    """
    error_log = os.path.join(job_dir, "ffmpeg.log")
    last_report = 0.0
    try:
        with open(error_log, "w", encoding="utf-8", errors="replace") as log:
            process = subprocess.Popen(args, cwd=job_dir, stdout=subprocess.PIPE,
                                       stderr=log, text=True)
            for line in process.stdout:
                key, _, value = line.strip().partition("=")
                if key in ("out_time_us", "out_time_ms") and value.isdigit():
                    fraction = min(0.99, int(value) / 1_000_000 / total)
                    if time.monotonic() - last_report > 0.5:
                        on_progress(fraction)
                        last_report = time.monotonic()
            process.wait()
    except OSError as error:
        return f"Could not start ffmpeg: {error}"
    if process.returncode != 0:
        with open(error_log, encoding="utf-8", errors="replace") as log:
            tail = log.read()[-800:]
        return "ffmpeg failed: " + tail.strip()
    return None
