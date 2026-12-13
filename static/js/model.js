// Timeline model: constants and pure functions shared by the editor and the preview.
// PARITY: these rules must match render.py (frame size, fades, overlay size).

export const WIDTH = 1280;
export const HEIGHT = 720;
export const FPS = 30;
export const MIN_DUR = 0.1;

// Top to bottom as shown in the timeline
export const TRACKS = [
    { id: "T", label: "Titles", accepts: ["text"] },
    { id: "V2", label: "Overlay", accepts: ["video", "image"] },
    { id: "V1", label: "Main", accepts: ["video", "image"] },
    { id: "A1", label: "Audio 1", accepts: ["audio"] },
    { id: "A2", label: "Audio 2", accepts: ["audio"] },
];
export const DRAW_ORDER = ["V1", "V2", "T"];

export const trackById = (id) => TRACKS.find((t) => t.id === id);
export const accepts = (trackId, type) => trackById(trackId)?.accepts.includes(type) ?? false;
export const clipEnd = (clip) => clip.start + clip.dur;
export const isActive = (clip, t) => t >= clip.start && t < clipEnd(clip);
export const hasMedia = (clip) => clip.type === "video" || clip.type === "audio";
export const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);
export const round3 = (v) => Math.round(v * 1000) / 1000;

export function duration(timeline) {
    return timeline.clips.reduce((max, c) => Math.max(max, clipEnd(c)), 0);
}

// Linear fade in/out, 0..1. Same as alpha_expression() and the fade filters in render.py.
export function fadeFactor(clip, t) {
    const local = t - clip.start;
    let factor = 1;
    if (clip.fadeIn > 0) factor = Math.min(factor, local / clip.fadeIn);
    if (clip.fadeOut > 0) factor = Math.min(factor, (clip.dur - local) / clip.fadeOut);
    return clamp(factor, 0, 1);
}

// Width of a picture-in-picture clip: even number of pixels, like even() in render.py
export function overlayWidth(scale) {
    return Math.max(2, Math.round((scale * WIDTH) / 2) * 2);
}

export function newId() {
    return "c" + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
}

// The longest a media clip can be, given where it starts in the source file
export function maxDuration(clip, asset) {
    if (!hasMedia(clip) || !asset) return Infinity;
    return asset.duration - clip.in;
}

export function clipsOnTrack(timeline, trackId, ignoreId = null) {
    return timeline.clips
        .filter((c) => c.track === trackId && c.id !== ignoreId)
        .sort((a, b) => a.start - b.start);
}

// Would a clip at [start, start+dur) overlap another clip on that track?
export function overlaps(timeline, trackId, start, dur, ignoreId = null) {
    const end = start + dur - 1e-6;
    return clipsOnTrack(timeline, trackId, ignoreId).some((c) => start < clipEnd(c) - 1e-6 && end > c.start);
}

// The requested start if it is free, otherwise the end of the track
export function freeStart(timeline, trackId, start, dur) {
    if (!overlaps(timeline, trackId, start, dur)) return start;
    return clipsOnTrack(timeline, trackId).reduce((max, c) => Math.max(max, clipEnd(c)), 0);
}

// A new clip for a media file or a title
export function makeClip(type, trackId, start, asset = null) {
    const clip = { id: newId(), type, track: trackId, start: round3(start), dur: 5, fadeIn: 0, fadeOut: 0 };
    if (type === "video" || type === "audio") {
        clip.assetId = asset.id;
        clip.in = 0;
        clip.dur = round3(asset.duration);
        clip.volume = 1;
    }
    if (type === "image") clip.assetId = asset.id;
    if (type === "text") Object.assign(clip, { text: "Your title", color: "#ffffff", size: 0.08, x: 0.5, y: 0.82, dur: 3 });
    if ((type === "video" || type === "image") && trackId === "V2") Object.assign(clip, { x: 0.78, y: 0.25, scale: 0.35 });
    return clip;
}

// Make sure V2-only and V1-only fields are right after a clip changes track
export function fixFieldsForTrack(clip) {
    if ((clip.type === "video" || clip.type === "image") && clip.track === "V2") {
        clip.x ??= 0.78;
        clip.y ??= 0.25;
        clip.scale ??= 0.35;
    }
}

// Keep fades inside the clip
export function clampFades(clip) {
    clip.fadeIn = clamp(clip.fadeIn || 0, 0, clip.dur);
    clip.fadeOut = clamp(clip.fadeOut || 0, 0, clip.dur);
    if (clip.fadeIn + clip.fadeOut > clip.dur) {
        const ratio = clip.dur / (clip.fadeIn + clip.fadeOut);
        clip.fadeIn = round3(clip.fadeIn * ratio);
        clip.fadeOut = round3(clip.fadeOut * ratio);
    }
}

// Cut a clip in two at time t. Returns the new right-hand clip, or null.
export function splitClip(timeline, clip, t) {
    if (t <= clip.start + MIN_DUR || t >= clipEnd(clip) - MIN_DUR) return null;
    const right = structuredClone(clip);
    right.id = newId();
    const leftDur = round3(t - clip.start);
    right.start = round3(t);
    right.dur = round3(clip.dur - leftDur);
    if (hasMedia(clip)) right.in = round3(clip.in + leftDur);
    clip.dur = leftDur;
    clip.fadeOut = 0;
    right.fadeIn = 0;
    clampFades(clip);
    clampFades(right);
    timeline.clips.push(right);
    return right;
}

export function formatTime(seconds, withFrames = true) {
    seconds = Math.max(0, seconds);
    const m = Math.floor(seconds / 60);
    const s = Math.floor(seconds % 60);
    const pad = (n) => String(n).padStart(2, "0");
    if (!withFrames) return `${m}:${pad(s)}`;
    const cs = Math.floor((seconds * 100) % 100);
    return `${pad(m)}:${pad(s)}.${pad(cs)}`;
}

// Undo/redo by storing snapshots of the whole timeline
export class History {
    constructor(timeline, limit = 100) {
        this.stack = [JSON.stringify(timeline)];
        this.index = 0;
        this.limit = limit;
    }
    push(timeline) {
        const snapshot = JSON.stringify(timeline);
        if (snapshot === this.stack[this.index]) return;
        this.stack = this.stack.slice(0, this.index + 1);
        this.stack.push(snapshot);
        if (this.stack.length > this.limit) this.stack.shift();
        this.index = this.stack.length - 1;
    }
    canUndo() { return this.index > 0; }
    canRedo() { return this.index < this.stack.length - 1; }
    undo() { return this.canUndo() ? JSON.parse(this.stack[--this.index]) : null; }
    redo() { return this.canRedo() ? JSON.parse(this.stack[++this.index]) : null; }
}
