# Cutboard
#### Video Demo: https://youtu.be/abMY0YTIego
#### Description:

Cutboard is a video editor that runs entirely in the web browser. After signing up, you upload your own clips, music and photos, lay them out on a multi-track timeline, add titles, a picture-in-picture overlay, fades and background music, and watch the result in a live preview. When the edit is finished, Cutboard renders it into a proper MP4 file that you can download and share.

I edit videos regularly, and I have always used editing software without really knowing how it works on the inside. For my final project I wanted to find out. How do you represent a timeline in data? How does a preview play several videos at once without them drifting apart? And how does that same edit become a finished video file? Cutboard is my answer to those questions.

The backend is written in Python with Flask and uses a SQLite database. The editor itself is plain JavaScript without a framework, styled with Bootstrap. All media processing is done by ffmpeg and ffprobe, which need to be installed on the machine running the server.

## What it can do

Each user has their own account and can keep any number of projects. The projects page shows a cover image, the length and the number of clips for each project, and lets you rename or delete them.

Every user also has a media library. You can upload videos (mp4, mov, webm, m4v), audio (mp3, wav, m4a, aac, ogg) and images (jpg, png, webp), either with the Upload button or by dragging files onto the library panel. I did not want to trust file extensions, so the server inspects every upload with ffprobe and rejects anything that is not real media. It also creates a thumbnail for videos and images and a waveform image for audio files. Some phones record in formats that browsers cannot play, such as HEVC on iPhones. Those files are converted to H.264 once, when they are uploaded, so the preview always works.

The timeline has five tracks: titles, an overlay track for picture-in-picture, the main video track and two audio tracks. Clips can be moved by dragging, trimmed by dragging their edges, moved between tracks that accept them, and dropped straight in from the library. They snap to each other and to the playhead, and two clips are not allowed to overlap on the same track. You can zoom the timeline with a slider or with Ctrl and the mouse wheel. There are tools to split a clip at the playhead, delete it, duplicate it, and undo or redo changes, and each one has a keyboard shortcut.

Selecting a clip opens its settings in the properties panel. Depending on the type of clip, you can change its start time, length, fades, volume, position and size on screen, and for titles the text, colour and font size. Every change is saved to the server automatically, so there is no save button to forget.

Exporting produces a 1280×720 video at 30 frames per second with H.264 video and AAC audio. It runs in the background, the editor shows a progress bar, and a download button appears when the file is ready.

## How the code is organised

`app.py` is the Flask application. It handles accounts, projects, the media library, autosaving and exports, along with the security checks described below. Uploaded files are stored under random names in `data/media`. Exports run in a background thread so the website stays responsive while ffmpeg is working.

`render.py` is the core of the project. It defines what a timeline looks like and contains three main functions. `normalize_timeline()` validates everything the browser sends. It checks that each clip is on a track that accepts its type, that it uses media belonging to the user, that all numbers are within sensible limits, and that no clip is longer than its source file. `build_export()` turns a timeline into an ffmpeg filter graph. It starts with a black background as long as the whole project, places each picture on top with the `overlay` filter, adds fades with `fade`, draws titles with `drawtext`, and delays and mixes all the audio with `adelay` and `amix`. `run_export()` then runs ffmpeg and reads its progress output, which drives the progress bar.

`media.py` contains everything related to inspecting and converting files: reading the duration, size and codecs, checking that a file matches its extension, converting videos the browser cannot play, and creating thumbnails and waveforms. It also finds the font used for titles. `helpers.py` holds `login_required`, `apology` and a small time formatter, following the pattern from the Finance problem set.

`schema.sql` creates four tables. `users` stores accounts, `assets` stores the media library, `projects` stores each project with its timeline, and `exports` keeps track of each render's status, progress and output file.

The JavaScript lives in `static/js`. `model.js` contains the timeline rules that the rest of the editor relies on: the list of tracks, fade calculations, overlap checks, splitting, and an undo history based on snapshots. `preview.js` draws the current frame onto a canvas and handles playback. `timeline.js` builds the timeline panel and handles all the mouse interaction: dragging, trimming, snapping, zooming and dropping. `editor.js` connects everything, including uploads, the properties panel, the toolbar, keyboard shortcuts, autosave and the export dialog. `api.js` is a small wrapper around `fetch` that attaches the CSRF token to every request. The HTML pages are in `templates`, and the styling is in `static/css/styles.css`.

## Design decisions

**Rendering on the server.** My first idea was to export in the browser by recording the preview canvas with `MediaRecorder`. I dropped it for three reasons. It can only record in real time, it produces WebM rather than MP4, and the result depends on how fast the user's computer is. Rendering with ffmpeg on the server gives a full-quality MP4 every time, and it let me build the most interesting part of the project in Python.

**Making the preview match the export.** This was the hardest problem. An editor is only useful if the exported video looks like what you saw while editing. The preview and the export use exactly the same rules: the same frame size, the same way of fitting a picture into the frame (scaled to fit, centred, with black bars), the same formula for overlay size, the same linear fades, and the same font file for titles. The server provides that font to the browser at `/font.ttf`. To check the result, I compared preview frames with frames from an exported file pixel by pixel. The average difference was about one step out of 255.

**Storing the timeline as JSON.** A timeline is a list of clips, and different clip types have different fields. A clips table would need many empty columns and several queries every time the editor autosaves. Instead, each project stores its timeline as a single JSON document. Autosaving is then one `UPDATE`, and the server validates the whole document every time.

**Keeping playback in sync.** When several videos play at once, they slowly drift apart. Rather than trusting any single video, the preview keeps its own clock using `performance.now()`. On every frame it compares each video's position with where it should be and corrects it if the gap is larger than a quarter of a second. Clips that are about to start are loaded slightly early so they appear on time.

**One export at a time.** ffmpeg is demanding on the processor, so only one export renders at once and the others wait in a queue. If the server is stopped in the middle of an export, that export is marked as failed the next time the server starts, instead of appearing to run forever.

**Security.** Every form and API request must include a CSRF token, which stops other websites from performing actions on behalf of a logged-in user. Every database query checks that the project, file or export belongs to the current user, and media files are only served to their owner. ffmpeg is always started without a shell, and title text is written to a file instead of being placed in the command, so nothing a user types can change what ffmpeg runs.

## Limitations

Exports are always landscape 1280×720, so vertical phone videos end up with black bars at the sides. A vertical export option is the first thing I would add next. Titles are limited to a single line. There is no speed control, no colour correction, and no transitions apart from fades. The preview also depends on the browser being able to play the video format, which is why some uploads are converted first.

## Testing

Running `python test_app.py` performs 33 automated checks against a temporary database, so real data is never touched. The tests cover registration and CSRF protection, accepted and rejected uploads, saving and validating timelines, users being unable to see or use each other's files, and deleting projects and media. They also include a full export. A short project is rendered, and the test then reads individual pixels from the MP4 to confirm that the main video, the fade-in, the overlay's position and size, and the black frames after the last clip are all correct. On top of that, I tested the editor by hand with real clips and music: adding, moving, trimming and splitting clips, undo and redo, playback sync, autosave after reloading the page, and exporting.

## Running the project

```
pip install -r requirements.txt
python -m flask run
```

Then open http://127.0.0.1:5000 in your browser. ffmpeg and ffprobe must be installed and available on the PATH. All data is stored in a `data/` folder, which is created automatically on first run.

