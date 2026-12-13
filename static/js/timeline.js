// The timeline panel: tracks, clips, ruler and playhead, with drag to move,
// drag edges to trim, snapping, zoom and drop-from-library.

import {
    MIN_DUR, TRACKS, accepts, clamp, clampFades, clipEnd, clipsOnTrack, duration,
    fixFieldsForTrack, formatTime, hasMedia, overlaps, round3,
} from "./model.js";

const SNAP_PIXELS = 8;
const DRAG_THRESHOLD = 3;
const TICK_STEPS = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600];

const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

export class Timeline {
    constructor(root, callbacks) {
        this.root = root;
        this.cb = callbacks;   // getTimeline, getAsset, getTime, getSelected, getSnap, onSeek, onSelect, onCommit, onLiveChange, onDropAsset, onReject
        this.pps = 60;         // pixels per second (zoom)
        this.drag = null;
        this.draggingAsset = null;   // set by the media library while an asset is dragged
        this.build();
    }

    build() {
        this.root.innerHTML = `
            <div class="tl-labels">
                <div class="tl-corner"></div>
                ${TRACKS.map((t) => `<div class="tl-label" data-track="${t.id}"><span class="tl-track-id">${t.id}</span>${t.label}</div>`).join("")}
            </div>
            <div class="tl-scroll">
                <div class="tl-inner">
                    <div class="tl-ruler"></div>
                    <div class="tl-rows">${TRACKS.map((t) => `<div class="tl-row" data-track="${t.id}"></div>`).join("")}</div>
                    <div class="tl-playhead"><div class="tl-playhead-knob"></div></div>
                </div>
            </div>`;
        this.scroll = this.root.querySelector(".tl-scroll");
        this.inner = this.root.querySelector(".tl-inner");
        this.ruler = this.root.querySelector(".tl-ruler");
        this.rows = [...this.root.querySelectorAll(".tl-row")];
        this.playhead = this.root.querySelector(".tl-playhead");

        this.ruler.addEventListener("pointerdown", (e) => this.startScrub(e));
        this.root.querySelector(".tl-rows").addEventListener("pointerdown", (e) => this.pointerDown(e));
        window.addEventListener("pointermove", (e) => this.pointerMove(e));
        window.addEventListener("pointerup", (e) => this.pointerUp(e));
        this.scroll.addEventListener("wheel", (e) => this.wheel(e), { passive: false });

        for (const row of this.rows) {
            row.addEventListener("dragover", (e) => {
                if (this.draggingAsset && accepts(row.dataset.track, this.draggingAsset.kind)) {
                    e.preventDefault();
                    row.classList.add("drop-target");
                }
            });
            row.addEventListener("dragleave", () => row.classList.remove("drop-target"));
            row.addEventListener("drop", (e) => {
                row.classList.remove("drop-target");
                if (!this.draggingAsset) return;
                e.preventDefault();
                this.cb.onDropAsset(this.draggingAsset, row.dataset.track, Math.max(0, this.timeAt(e.clientX)));
            });
        }
    }

    // ---------- geometry

    timeAt(clientX) {
        return (clientX - this.inner.getBoundingClientRect().left) / this.pps;
    }

    rowAt(clientY) {
        return this.rows.find((row) => {
            const r = row.getBoundingClientRect();
            return clientY >= r.top && clientY < r.bottom;
        });
    }

    setZoom(pps, anchorTime = null) {
        const old = this.pps;
        this.pps = clamp(pps, 8, 400);
        if (anchorTime != null) {
            const offset = anchorTime * old - this.scroll.scrollLeft;
            this.render();
            this.scroll.scrollLeft = anchorTime * this.pps - offset;
        } else {
            this.render();
        }
        return this.pps;
    }

    // ---------- drawing

    render() {
        const timeline = this.cb.getTimeline();
        const total = duration(timeline);
        const width = Math.max((total + 30) * this.pps, this.scroll.clientWidth);
        this.inner.style.width = `${width}px`;
        this.renderRuler(width / this.pps);

        const selected = this.cb.getSelected();
        for (const row of this.rows) {
            const html = clipsOnTrack(timeline, row.dataset.track).map((clip) => this.clipHtml(clip, clip.id === selected)).join("");
            row.innerHTML = html;
        }
        this.setPlayhead(this.cb.getTime());
    }

    renderRuler(seconds) {
        const step = TICK_STEPS.find((s) => s * this.pps >= 80) || 600;
        let html = "";
        for (let t = 0; t <= seconds; t += step / 2) {
            const major = Math.abs(t / step - Math.round(t / step)) < 1e-6;
            html += `<div class="tick${major ? " major" : ""}" style="left:${t * this.pps}px">${major ? formatTime(t, false) : ""}</div>`;
        }
        this.ruler.innerHTML = html;
    }

    clipHtml(clip, selected) {
        const asset = clip.assetId != null ? this.cb.getAsset(clip.assetId) : null;
        const name = clip.type === "text" ? clip.text : asset?.name ?? "Missing media";
        let bg = "";
        if ((clip.type === "video" || clip.type === "image") && asset?.thumb) {
            bg = `background-image:url('${asset.thumb}')`;
        } else if (clip.type === "audio" && asset?.waveform) {
            bg = `background-image:url('${asset.waveform}');background-size:${asset.duration * this.pps}px 100%;` +
                 `background-position:${-clip.in * this.pps}px 0;background-repeat:no-repeat`;
        }
        const invalid = this.drag?.invalid && this.drag.clip.id === clip.id;
        return `<div class="clip type-${clip.type}${selected ? " selected" : ""}${invalid ? " invalid" : ""}"
                     data-id="${clip.id}" style="left:${clip.start * this.pps}px;width:${Math.max(clip.dur * this.pps, 4)}px"
                     title="${escapeHtml(name)} · ${formatTime(clip.dur)}">
                    <div class="clip-bg" style="${bg}"></div>
                    ${clip.fadeIn > 0 ? `<div class="clip-fade in" style="width:${clip.fadeIn * this.pps}px"></div>` : ""}
                    ${clip.fadeOut > 0 ? `<div class="clip-fade out" style="width:${clip.fadeOut * this.pps}px"></div>` : ""}
                    <span class="clip-label">${escapeHtml(name)}</span>
                    <div class="clip-handle left"></div><div class="clip-handle right"></div>
                </div>`;
    }

    setPlayhead(t) {
        this.playhead.style.transform = `translateX(${t * this.pps}px)`;
    }

    // Keep the playhead on screen during playback
    follow(t) {
        const x = t * this.pps;
        const view = this.scroll;
        if (x > view.scrollLeft + view.clientWidth - 40 || x < view.scrollLeft) {
            view.scrollLeft = Math.max(0, x - 80);
        }
    }

    // ---------- snapping

    snapPoints(ignoreId) {
        const points = [0];
        if (this.cb.getSnap()) {
            points.push(this.cb.getTime());
            for (const c of this.cb.getTimeline().clips) {
                if (c.id !== ignoreId) points.push(c.start, clipEnd(c));
            }
        }
        return points;
    }

    // Returns the nearest snap point within range, or null
    nearest(value, points) {
        if (!this.cb.getSnap()) return null;
        const range = SNAP_PIXELS / this.pps;
        let best = null;
        for (const p of points) {
            if (Math.abs(p - value) <= range && (best === null || Math.abs(p - value) < Math.abs(best - value))) best = p;
        }
        return best;
    }

    // ---------- pointer interaction

    startScrub(e) {
        e.preventDefault();
        this.drag = { mode: "scrub" };
        this.cb.onSeek(Math.max(0, this.timeAt(e.clientX)));
    }

    pointerDown(e) {
        if (e.button !== 0) return;
        const clipEl = e.target.closest(".clip");
        if (!clipEl) {
            this.cb.onSelect(null);
            this.cb.onSeek(Math.max(0, this.timeAt(e.clientX)));
            this.drag = { mode: "scrub" };
            return;
        }
        e.preventDefault();
        const clip = this.cb.getTimeline().clips.find((c) => c.id === clipEl.dataset.id);
        if (!clip) return;
        this.cb.onSelect(clip.id);
        let mode = "move";
        if (e.target.classList.contains("clip-handle")) mode = e.target.classList.contains("left") ? "trim-left" : "trim-right";
        this.drag = {
            mode, clip, x0: e.clientX, moved: false, invalid: false,
            orig: { start: clip.start, dur: clip.dur, in: clip.in, track: clip.track, fadeIn: clip.fadeIn, fadeOut: clip.fadeOut },
            points: this.snapPoints(clip.id),
        };
    }

    pointerMove(e) {
        const drag = this.drag;
        if (!drag) return;
        if (drag.mode === "scrub") {
            this.cb.onSeek(Math.max(0, this.timeAt(e.clientX)));
            return;
        }
        // Ignore tiny movements so a click doesn't nudge the clip
        const smallMove = Math.abs(e.clientX - drag.x0) < DRAG_THRESHOLD;
        if (!drag.moved && smallMove && !(drag.mode === "move" && this.rowChanged(drag, e))) return;
        drag.moved = true;

        const timeline = this.cb.getTimeline();
        const { clip, orig } = drag;
        const dx = (e.clientX - drag.x0) / this.pps;

        if (drag.mode === "move") {
            let start = Math.max(0, orig.start + dx);
            const snapStart = this.nearest(start, drag.points);
            const snapEnd = this.nearest(start + orig.dur, drag.points);
            if (snapStart !== null && (snapEnd === null || Math.abs(snapStart - start) <= Math.abs(snapEnd - start - orig.dur))) start = snapStart;
            else if (snapEnd !== null) start = Math.max(0, snapEnd - orig.dur);
            const row = this.rowAt(e.clientY);
            if (row && accepts(row.dataset.track, clip.type)) clip.track = row.dataset.track;
            clip.start = round3(start);
            fixFieldsForTrack(clip);
            drag.invalid = overlaps(timeline, clip.track, clip.start, clip.dur, clip.id);
        } else if (drag.mode === "trim-left") {
            const end = orig.start + orig.dur;
            let min = 0;
            if (hasMedia(clip)) min = Math.max(min, orig.start - orig.in);
            for (const other of clipsOnTrack(timeline, clip.track, clip.id)) {
                if (clipEnd(other) <= orig.start + 1e-6) min = Math.max(min, clipEnd(other));
            }
            let start = orig.start + dx;
            start = this.nearest(start, drag.points) ?? start;
            start = clamp(start, min, end - MIN_DUR);
            clip.start = round3(start);
            clip.dur = round3(end - start);
            if (hasMedia(clip)) clip.in = round3(orig.in + (clip.start - orig.start));
            clip.fadeIn = orig.fadeIn;
            clip.fadeOut = orig.fadeOut;
            clampFades(clip);
        } else {
            let max = Infinity;
            for (const other of clipsOnTrack(timeline, clip.track, clip.id)) {
                if (other.start >= orig.start + orig.dur - 1e-6) max = Math.min(max, other.start);
            }
            if (hasMedia(clip)) {
                const asset = this.cb.getAsset(clip.assetId);
                max = Math.min(max, clip.start + asset.duration - clip.in);
            }
            let end = orig.start + orig.dur + dx;
            end = this.nearest(end, drag.points) ?? end;
            end = clamp(end, clip.start + MIN_DUR, max);
            clip.dur = round3(end - clip.start);
            clip.fadeIn = orig.fadeIn;
            clip.fadeOut = orig.fadeOut;
            clampFades(clip);
        }
        this.render();
        this.cb.onLiveChange();
    }

    rowChanged(drag, e) {
        const row = this.rowAt(e.clientY);
        return row && row.dataset.track !== drag.orig.track;
    }

    pointerUp() {
        const drag = this.drag;
        this.drag = null;
        if (!drag || drag.mode === "scrub" || !drag.moved) return;
        if (drag.invalid) {
            Object.assign(drag.clip, drag.orig);
            this.cb.onReject("Clips can't overlap on the same track.");
            this.render();
            this.cb.onLiveChange();
            return;
        }
        this.cb.onCommit();
    }

    wheel(e) {
        if (!e.ctrlKey && !e.metaKey) return;   // plain wheel scrolls; Ctrl+wheel zooms
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.2 : 1 / 1.2;
        this.cb.onZoom(this.setZoom(this.pps * factor, this.timeAt(e.clientX)));
    }
}
