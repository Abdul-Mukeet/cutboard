"""
Automated tests for Cutboard, including a real ffmpeg export whose frames are checked.
Run with:  python test_app.py      (needs ffmpeg and ffprobe installed)

Everything happens in a temporary folder, so your real projects are never touched.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time

TEMP = tempfile.mkdtemp()
os.environ["CUTBOARD_DATA"] = os.path.join(TEMP, "data")
import app as cutboard  # noqa: E402

passed = failed = 0


def check(condition, description):
    global passed, failed
    passed, failed = (passed + 1, failed) if condition else (passed, failed + 1)
    print(f"  {'PASS' if condition else 'FAIL'}  {description}")


def make_media():
    """Create small test files with ffmpeg: a red video with a tone, a blue image, a sine wave."""
    files = {
        "red.mp4": ["-f", "lavfi", "-i", "color=c=red:s=640x360:r=30:d=2", "-f", "lavfi",
                    "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest"],
        "blue.png": ["-f", "lavfi", "-i", "color=c=blue:s=200x200", "-frames:v", "1"],
        "tone.wav": ["-f", "lavfi", "-i", "sine=frequency=220:duration=3"],
    }
    for name, args in files.items():
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args, os.path.join(TEMP, name)], check=True)
    with open(os.path.join(TEMP, "fake.mp4"), "wb") as fh:
        fh.write(b"this is not a video")


def pixel(video, t, x, y):
    """RGB of one pixel of the frame at time t."""
    raw = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", str(t), "-i", video,
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    i = (y * 1280 + x) * 3
    return tuple(raw[i:i + 3])


def token(client):
    page = client.get("/login").get_data(as_text=True) if not hasattr(client, "_logged") else client.get("/").get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([0-9a-f]+)"', page).group(1)


def upload(client, csrf, name):
    with open(os.path.join(TEMP, name), "rb") as fh:
        return client.post("/api/assets", data={"file": (fh, name)}, headers={"X-CSRF-Token": csrf},
                           content_type="multipart/form-data")


def main():
    make_media()
    c = cutboard.app.test_client()

    print("Accounts and security")
    check(c.get("/").status_code == 302, "projects page requires login")
    csrf = token(c)
    r = c.post("/register", data={"username": "abdul", "password": "secret123", "confirmation": "secret123"})
    check(r.status_code == 400, "form without CSRF token is rejected")
    r = c.post("/register", data={"username": "abdul", "password": "secret123", "confirmation": "secret123", "csrf_token": csrf})
    check(r.status_code == 302, "register works")
    c._logged = True
    csrf = token(c)

    print("Media library")
    r = upload(c, csrf, "red.mp4")
    check(r.status_code == 201 and r.json["asset"]["kind"] == "video" and abs(r.json["asset"]["duration"] - 2) < 0.1, "upload video (probed duration)")
    video = r.json["asset"]
    check(video["hasAudio"] and video["thumb"], "video has audio and a thumbnail")
    r = upload(c, csrf, "blue.png")
    check(r.status_code == 201 and r.json["asset"]["kind"] == "image", "upload image")
    image = r.json["asset"]
    r = upload(c, csrf, "tone.wav")
    check(r.status_code == 201 and r.json["asset"]["kind"] == "audio" and r.json["asset"]["waveform"], "upload audio with waveform")
    audio = r.json["asset"]
    r = upload(c, csrf, "fake.mp4")
    check(r.status_code == 400, "fake video file is rejected")
    check(c.get(video["url"]).status_code == 200, "owner can stream media")

    print("Projects and saving")
    r = c.post("/projects", data={"name": "Test edit", "csrf_token": csrf})
    project_id = int(r.location.rsplit("/", 1)[1])
    page = c.get(f"/project/{project_id}").get_data(as_text=True)
    check("editor-data" in page and "Test edit" in page, "editor page loads")

    timeline = {"version": 1, "clips": [
        {"id": "v1", "type": "video", "track": "V1", "assetId": video["id"], "start": 0, "in": 0, "dur": 2,
         "volume": 1, "fadeIn": 0.5, "fadeOut": 0},
        {"id": "img", "type": "image", "track": "V2", "assetId": image["id"], "start": 0.5, "dur": 2,
         "x": 0.25, "y": 0.25, "scale": 0.2, "fadeIn": 0, "fadeOut": 0},
        {"id": "txt", "type": "text", "track": "T", "start": 1, "dur": 1.5, "text": "Hello 100% {test}",
         "color": "#ffffff", "size": 0.1, "x": 0.5, "y": 0.8, "fadeIn": 0.2, "fadeOut": 0.2},
        {"id": "a1", "type": "audio", "track": "A1", "assetId": audio["id"], "start": 0, "in": 0, "dur": 3,
         "volume": 0.8, "fadeIn": 0, "fadeOut": 1},
    ]}
    save_url = f"/api/project/{project_id}"
    headers = {"X-CSRF-Token": csrf}
    r = c.put(save_url, json={"timeline": timeline}, headers=headers)
    check(r.status_code == 200 and len(r.json["timeline"]["clips"]) == 4, "save a valid timeline")
    bad = json.loads(json.dumps(timeline))
    bad["clips"][0]["track"] = "A1"
    check(c.put(save_url, json={"timeline": bad}, headers=headers).status_code == 400, "video on an audio track is rejected")
    bad = json.loads(json.dumps(timeline))
    bad["clips"][0]["assetId"] = 9999
    check(c.put(save_url, json={"timeline": bad}, headers=headers).status_code == 400, "unknown media is rejected")
    long = json.loads(json.dumps(timeline))
    long["clips"][0]["dur"] = 50
    r = c.put(save_url, json={"timeline": long}, headers=headers)
    check(r.status_code == 200 and r.json["timeline"]["clips"][0]["dur"] == 2, "clip longer than its file is trimmed")
    c.put(save_url, json={"timeline": timeline}, headers=headers)

    print("Export (real ffmpeg render)")
    r = c.post(f"/api/project/{project_id}/export", headers=headers)
    check(r.status_code == 202, "export starts")
    export_id = r.json["export"]["id"]
    for _ in range(240):
        status = c.get(f"/api/export/{export_id}").json["export"]
        if status["status"] in ("done", "failed"):
            break
        time.sleep(0.5)
    check(status["status"] == "done", f"export finishes ({status['status']} {status.get('error') or ''})")
    if status["status"] == "done":
        r = c.get(status["download"])
        out = os.path.join(TEMP, "out.mp4")
        with open(out, "wb") as fh:
            fh.write(r.data)
        info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                                          "-show_streams", out], capture_output=True, text=True).stdout)
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        check((v["width"], v["height"]) == (1280, 720), "output is 1280x720")
        check(any(s["codec_type"] == "audio" for s in info["streams"]), "output has sound")
        check(abs(float(info["format"]["duration"]) - 3.0) < 0.15, "output is 3 seconds long")
        r_, g_, b_ = pixel(out, 1.5, 640, 400)
        check(r_ > 180 and g_ < 70 and b_ < 70, f"main video shows red in the middle at 1.5 s {r_, g_, b_}")
        r_, g_, b_ = pixel(out, 0.1, 640, 400)
        check(r_ < 90, f"fade-in: frame near the start is still dark {r_, g_, b_}")
        r_, g_, b_ = pixel(out, 1.5, 320, 180)
        check(b_ > 180 and r_ < 70, f"overlay image is blue at its x/y position {r_, g_, b_}")
        r_, g_, b_ = pixel(out, 1.5, 320 + 140, 180)
        check(r_ > 180 and b_ < 70, f"overlay is the right size (red just outside it) {r_, g_, b_}")
        r_, g_, b_ = pixel(out, 2.8, 640, 360)
        check(max(r_, g_, b_) < 30, f"after the video ends the frame is black {r_, g_, b_}")

    print("Privacy between users")
    other = cutboard.app.test_client()
    csrf2 = token(other)
    other.post("/register", data={"username": "other", "password": "secret123", "confirmation": "secret123", "csrf_token": csrf2})
    other._logged = True
    csrf2 = token(other)
    check(other.get(f"/project/{project_id}").status_code == 404, "another user cannot open my project")
    check(other.get(video["url"]).status_code == 404, "another user cannot stream my media")
    check(other.get(f"/api/export/{export_id}").status_code == 404, "another user cannot see my export")
    r = other.put(save_url, json={"timeline": timeline}, headers={"X-CSRF-Token": csrf2})
    check(r.status_code == 404, "another user cannot save over my project")
    own = other.post("/projects", data={"name": "Mine", "csrf_token": csrf2}).location.rsplit("/", 1)[1]
    r = other.put(f"/api/project/{own}", json={"timeline": timeline}, headers={"X-CSRF-Token": csrf2})
    check(r.status_code == 400, "another user cannot use my media in their project")

    print("Deleting")
    r = c.delete(f"/api/assets/{video['id']}", headers=headers)
    check(r.status_code == 409, "media used in a project can't be deleted")
    r = c.post(f"/project/{project_id}/delete", data={"csrf_token": csrf})
    check(r.status_code == 302, "delete project")
    r = c.delete(f"/api/assets/{video['id']}", headers=headers)
    check(r.status_code == 200, "media can be deleted once unused")
    check(not os.listdir(os.path.join(TEMP, "data", "exports")), "export files are removed with the project")

    print(f"\n{passed} passed, {failed} failed")
    return failed


if __name__ == "__main__":
    try:
        failures = main()
    finally:
        shutil.rmtree(TEMP, ignore_errors=True)
    raise SystemExit(1 if failures else 0)
