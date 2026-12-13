// Live preview: draws the timeline at time t onto a <canvas> and plays it back.
// PARITY: how pictures, overlays, fades and titles are drawn matches render.py.

import { WIDTH, HEIGHT, DRAW_ORDER, clamp, duration, fadeFactor, hasMedia, isActive, overlayWidth } from "./model.js";

const RESYNC_SECONDS = 0.25;   // re-seek a playing video if it drifts more than this
const PREROLL_SECONDS = 1.0;   // get upcoming clips ready this long before they start

export class Preview {
    constructor(canvas, { getTimeline, getAsset, onTime, onStateChange }) {
        this.canvas = canvas;
        this.ctx = canvas.getContext("2d");
        canvas.width = WIDTH;
        canvas.height = HEIGHT;
        this.getTimeline = getTimeline;
        this.getAsset = getAsset;
        this.onTime = onTime;
        this.onStateChange = onStateChange;
        this.t = 0;
        this.playing = false;
        this.elements = new Map();   // clip id -> <video>/<audio> (one each, so a file can be used twice)
        this.images = new Map();     // asset id -> <img>
        this.drawQueued = false;
        this.fontFamily = "Arial, sans-serif";
    }

    async loadFont(url) {
        if (!url) return;
        try {
            const face = new FontFace("CutboardTitle", `url(${url})`);
            await face.load();
            document.fonts.add(face);
            this.fontFamily = "CutboardTitle";
            this.requestDraw();
        } catch { /* keep the fallback font */ }
    }

    // ---------- media elements

    element(clip) {
        const asset = this.getAsset(clip.assetId);
        let entry = this.elements.get(clip.id);
        if (entry && entry.assetId !== clip.assetId) {
            this.releaseElement(clip.id);
            entry = null;
        }
        if (!entry) {
            const el = document.createElement(clip.type === "audio" ? "audio" : "video");
            el.preload = "auto";
            el.playsInline = true;
            el.src = asset.url;
            el.addEventListener("seeked", () => {
                if (el.pendingTime != null) {
                    const next = el.pendingTime;
                    el.pendingTime = null;
                    el.currentTime = next;
                }
                this.requestDraw();
            });
            el.addEventListener("loadeddata", () => this.requestDraw());
            entry = { el, assetId: clip.assetId };
            this.elements.set(clip.id, entry);
        }
        return entry.el;
    }

    releaseElement(id) {
        const entry = this.elements.get(id);
        if (!entry) return;
        entry.el.pause();
        entry.el.removeAttribute("src");
        entry.el.load();
        this.elements.delete(id);
    }

    image(assetId) {
        let img = this.images.get(assetId);
        if (!img) {
            img = new Image();
            img.onload = () => this.requestDraw();
            img.src = this.getAsset(assetId).url;
            this.images.set(assetId, img);
        }
        return img;
    }

    // Seek without piling up seeks while the user scrubs quickly
    seekElement(el, time) {
        if (el.seeking) el.pendingTime = time;
        else if (Math.abs(el.currentTime - time) > 0.01) el.currentTime = time;
    }

    // Remove elements of clips that were deleted
    cleanup() {
        const ids = new Set(this.getTimeline().clips.map((c) => c.id));
        for (const id of [...this.elements.keys()]) if (!ids.has(id)) this.releaseElement(id);
    }

    // ---------- keeping media in step with the clock

    syncMedia(t) {
        for (const clip of this.getTimeline().clips) {
            if (!hasMedia(clip) || !this.getAsset(clip.assetId)) continue;
            const el = this.element(clip);
            const local = clip.in + (t - clip.start);
            if (isActive(clip, t)) {
                el.volume = clamp(clip.volume * fadeFactor(clip, t), 0, 1);
                if (this.playing) {
                    if (el.paused) {
                        el.currentTime = local;
                        el.play().catch(() => {});
                    } else if (Math.abs(el.currentTime - local) > RESYNC_SECONDS) {
                        el.currentTime = local;
                    }
                } else {
                    if (!el.paused) el.pause();
                    this.seekElement(el, local);
                }
            } else {
                if (!el.paused) el.pause();
                const upcoming = clip.start - t;
                if (upcoming > 0 && upcoming < PREROLL_SECONDS) this.seekElement(el, clip.in);
            }
        }
    }

    // ---------- drawing

    requestDraw() {
        if (this.drawQueued) return;
        this.drawQueued = true;
        requestAnimationFrame(() => {
            this.drawQueued = false;
            this.draw(this.t);
        });
    }

    draw(t) {
        const ctx = this.ctx;
        const timeline = this.getTimeline();
        ctx.globalAlpha = 1;
        ctx.fillStyle = "#000";
        ctx.fillRect(0, 0, WIDTH, HEIGHT);

        for (const trackId of DRAW_ORDER) {
            const clips = timeline.clips
                .filter((c) => c.track === trackId && isActive(c, t))
                .sort((a, b) => a.start - b.start);
            for (const clip of clips) {
                ctx.globalAlpha = fadeFactor(clip, t);
                if (clip.type === "text") this.drawText(clip);
                else this.drawPicture(clip);
            }
        }
        ctx.globalAlpha = 1;
    }

    drawPicture(clip) {
        if (!this.getAsset(clip.assetId)) return;
        let source, sw, sh;
        if (clip.type === "video") {
            source = this.element(clip);
            if (source.readyState < 2) return;
            sw = source.videoWidth;
            sh = source.videoHeight;
        } else {
            source = this.image(clip.assetId);
            if (!source.complete || !source.naturalWidth) return;
            sw = source.naturalWidth;
            sh = source.naturalHeight;
        }
        if (!sw || !sh) return;

        let dx, dy, dw, dh;
        if (clip.track === "V1") {
            // "contain": same as scale=...:force_original_aspect_ratio=decrease + pad
            const scale = Math.min(WIDTH / sw, HEIGHT / sh);
            dw = sw * scale;
            dh = sh * scale;
            dx = (WIDTH - dw) / 2;
            dy = (HEIGHT - dh) / 2;
        } else {
            dw = overlayWidth(clip.scale);
            dh = Math.round((dw * sh) / sw / 2) * 2;
            dx = Math.round(clip.x * WIDTH - dw / 2);
            dy = clip.y * HEIGHT - dh / 2;
        }
        this.ctx.drawImage(source, dx, dy, dw, dh);
    }

    drawText(clip) {
        const ctx = this.ctx;
        const size = Math.round(clip.size * HEIGHT);
        const border = Math.max(1, Math.round(size * 0.06));
        ctx.font = `${size}px ${this.fontFamily}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "alphabetic";
        // Centre the glyphs' real box on (x, y), like x=X-text_w/2:y=Y-text_h/2 in drawtext
        const m = ctx.measureText(clip.text);
        const ascent = m.actualBoundingBoxAscent;
        const descent = m.actualBoundingBoxDescent;
        const x = clip.x * WIDTH;
        const baseline = clip.y * HEIGHT - (ascent + descent) / 2 + ascent;
        ctx.lineJoin = "round";
        ctx.lineWidth = border * 2;
        ctx.strokeStyle = "rgba(0, 0, 0, 0.6)";
        ctx.strokeText(clip.text, x, baseline);
        ctx.fillStyle = clip.color;
        ctx.fillText(clip.text, x, baseline);
    }

    // ---------- transport

    seek(t) {
        const total = duration(this.getTimeline());
        this.t = clamp(t, 0, Math.max(total, 0));
        if (this.playing) {
            this.clockStart = performance.now();
            this.clockT = this.t;
        }
        this.syncMedia(this.t);
        this.requestDraw();
        this.onTime(this.t);
    }

    play() {
        const total = duration(this.getTimeline());
        if (total <= 0) return;
        if (this.t >= total - 0.01) this.t = 0;
        this.playing = true;
        this.clockStart = performance.now();
        this.clockT = this.t;
        this.onStateChange(true);
        const tick = () => {
            if (!this.playing) return;
            const end = duration(this.getTimeline());
            this.t = this.clockT + (performance.now() - this.clockStart) / 1000;
            if (this.t >= end) {
                this.t = end;
                this.pause();
                this.draw(this.t);
                this.onTime(this.t);
                return;
            }
            this.syncMedia(this.t);
            this.draw(this.t);
            this.onTime(this.t);
            requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
    }

    pause() {
        this.playing = false;
        for (const { el } of this.elements.values()) el.pause();
        this.syncMedia(this.t);
        this.onStateChange(false);
    }

    toggle() {
        if (this.playing) this.pause();
        else this.play();
    }

    // Called after any edit
    refresh() {
        this.cleanup();
        this.syncMedia(this.t);
        this.requestDraw();
    }
}
