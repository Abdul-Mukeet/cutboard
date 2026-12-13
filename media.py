"""
Everything that inspects or converts media files, using ffprobe and ffmpeg.
"""

import json
import os
import shutil
import subprocess

VIDEO_EXTENSIONS = {"mp4", "webm", "mov", "m4v"}
AUDIO_EXTENSIONS = {"mp3", "wav", "m4a", "aac", "ogg"}
IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}

# Codecs that Chrome, Edge and Firefox can all play, so the preview works
BROWSER_VIDEO_CODECS = {"h264", "vp8", "vp9", "av1"}
BROWSER_AUDIO_CODECS = {"aac", "mp3", "opus", "vorbis", "flac"}

# Fonts we try, in order, for text titles. The SAME file is used by the browser
# preview (served at /font.ttf) and by ffmpeg's drawtext, so titles match.
FONT_CANDIDATES = [
    os.environ.get("CUTBOARD_FONT", ""),
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
]


class MediaError(Exception):
    """A media file could not be read or converted."""


def ffmpeg_path():
    return shutil.which("ffmpeg")


def ffprobe_path():
    return shutil.which("ffprobe")


def tools_available():
    return ffmpeg_path() is not None and ffprobe_path() is not None


def find_font():
    for path in FONT_CANDIDATES:
        if path and os.path.isfile(path):
            return path
    return None


def kind_for_extension(extension):
    """'mp4' -> 'video', 'mp3' -> 'audio', 'png' -> 'image', else None."""
    extension = extension.lower()
    if extension in VIDEO_EXTENSIONS:
        return "video"
    if extension in AUDIO_EXTENSIONS:
        return "audio"
    if extension in IMAGE_EXTENSIONS:
        return "image"
    return None


def run(args, timeout=600):
    """Run a command without a shell; raise MediaError if it fails."""
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MediaError(f"Could not process the file ({error.__class__.__name__}).")
    if result.returncode != 0:
        raise MediaError("Could not process that file. Is it a valid media file?")
    return result.stdout


def probe(path):
    """Read duration, size, codecs and whether there is audio."""
    output = run([ffprobe_path(), "-v", "error", "-print_format", "json",
                  "-show_format", "-show_streams", path], timeout=60)
    try:
        info = json.loads(output)
    except json.JSONDecodeError:
        raise MediaError("Could not read that file.")

    streams = info.get("streams", [])
    # Ignore cover art pictures inside music files
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    try:
        duration = float(info.get("format", {}).get("duration") or 0)
    except ValueError:
        duration = 0.0

    return {
        "duration": duration,
        "width": video.get("width") if video else None,
        "height": video.get("height") if video else None,
        "video_codec": video.get("codec_name") if video else None,
        "audio_codec": audio.get("codec_name") if audio else None,
        "has_video": video is not None,
        "has_audio": audio is not None,
    }


def check_kind(info, kind):
    """Make sure the file really contains what its extension says."""
    if kind == "video" and not (info["has_video"] and info["duration"] > 0):
        raise MediaError("That video has no picture or no length.")
    if kind == "audio" and not (info["has_audio"] and info["duration"] > 0):
        raise MediaError("That audio file has no sound or no length.")
    if kind == "image" and not info["has_video"]:
        raise MediaError("That image could not be read.")


def browser_playable(info):
    """True if the browser can preview this video without converting it."""
    if info["video_codec"] not in BROWSER_VIDEO_CODECS:
        return False
    if info["has_audio"] and info["audio_codec"] not in BROWSER_AUDIO_CODECS:
        return False
    return True


def transcode_for_browser(source, target):
    """Convert e.g. an iPhone HEVC .mov into an H.264/AAC .mp4 the browser can play."""
    run([ffmpeg_path(), "-hide_banner", "-y", "-nostdin", "-i", source,
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", target], timeout=3600)


def make_thumbnail(path, kind, info, target):
    """Save a small JPEG preview of a video or image."""
    args = [ffmpeg_path(), "-hide_banner", "-y", "-nostdin"]
    if kind == "video":
        args += ["-ss", f"{min(1.0, info['duration'] / 2):.3f}"]
    args += ["-i", path, "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", target]
    run(args, timeout=120)


def make_waveform(path, target):
    """Save a picture of an audio file's waveform for the timeline."""
    run([ffmpeg_path(), "-hide_banner", "-y", "-nostdin", "-i", path,
         "-filter_complex", "aformat=channel_layouts=mono,showwavespic=s=1600x120:colors=0x7dd3fc",
         "-frames:v", "1", target], timeout=300)
