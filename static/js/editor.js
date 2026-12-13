// Editor page: connects the media library, preview, timeline, properties panel,
// toolbar, keyboard shortcuts, autosave and export.

import { request, upload } from "./api.js";
import {
    History, MIN_DUR, accepts, clamp, clampFades, clipEnd, duration, fixFieldsForTrack, formatTime,
    freeStart, hasMedia, isActive, makeClip, maxDuration, newId, overlaps, round3, splitClip,
} from "./model.js";
import { Preview } from "./preview.js";
import { Timeline } from "./timeline.js";

const data = JSON.parse(document.getElementById("editor-data").textContent);
const $ = (selector) => document.querySelector(selector);
const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// ---------------------------------------------------------------- state

const state = {
    timeline: data.project.timeline,
    assets: new Map(data.assets.map((a) => [a.id, a])),
    selected: null,
    snap: true,
    time: 0,
};
const history = new History(state.timeline);
const getClip = (id) => state.timeline.clips.find((c) => c.id === id);
const selectedClip = () => (state.selected ? getClip(state.selected) : null);

// ---------------------------------------------------------------- preview & timeline

const preview = new Preview($("#preview-canvas"), {
    getTimeline: () => state.timeline,
    getAsset: (id) => state.assets.get(id),
    onTime: (t) => {
        state.time = t;
        timeline.setPlayhead(t);
        if (preview.playing) timeline.follow(t);
        updateTimeDisplay();
    },
    onStateChange: (playing) => {
        $("#btn-play").innerHTML = playing ? "&#10074;&#10074;" : "&#9654;";
        $("#btn-play").title = playing ? "Pause (Space)" : "Play (Space)";
    },
});

const timeline = new Timeline($("#timeline"), {
    getTimeline: () => state.timeline,
    getAsset: (id) => state.assets.get(id),
    getTime: () => state.time,
    getSelected: () => state.selected,
    getSnap: () => state.snap,
    onSeek: (t) => preview.seek(t),
    onSelect: (id) => select(id),
    onCommit: () => commit(),
    onLiveChange: () => { preview.refresh(); updateTimeDisplay(); },
    onDropAsset: (asset, trackId, t) => addAssetToTimeline(asset, trackId, t),
    onReject: (message) => toast(message, "warning"),
    onZoom: (pps) => { $("#zoom").value = pps; },
});

// Call after every finished edit: saves an undo step, redraws and autosaves
function commit() {
    history.push(state.timeline);
    refreshAll();
    scheduleSave();
}

function refreshAll() {
    if (state.selected && !selectedClip()) state.selected = null;
    timeline.render();
    preview.refresh();
    renderProperties();
    updateTimeDisplay();
    updateButtons();
}

function select(id) {
    state.selected = id;
    timeline.render();
    renderProperties();
    updateButtons();
}

function updateTimeDisplay() {
    $("#time-current").textContent = formatTime(state.time);
    $("#time-total").textContent = formatTime(duration(state.timeline));
}

function updateButtons() {
    $("#btn-undo").disabled = !history.canUndo();
    $("#btn-redo").disabled = !history.canRedo();
    const clip = selectedClip();
    $("#btn-delete").disabled = !clip;
    $("#btn-split").disabled = !clipToSplit();
}

function toast(message, kind = "info") {
    const el = document.createElement("div");
    el.className = `toast-msg toast-${kind}`;
    el.textContent = message;
    $("#toasts").appendChild(el);
    setTimeout(() => el.classList.add("hide"), 3200);
    setTimeout(() => el.remove(), 3700);
}

// ---------------------------------------------------------------- editing actions

function addAssetToTimeline(asset, trackId = null, at = null) {
    const type = asset.kind;
    if (!trackId) trackId = type === "audio" ? "A1" : "V1";
    if (!accepts(trackId, type)) return;
    const clip = makeClip(type, trackId, at ?? state.time, asset);
    let start = freeStart(state.timeline, trackId, clip.start, clip.dur);
    // For audio, try the second audio track before pushing to the end
    if (type === "audio" && at == null && start !== clip.start && !overlaps(state.timeline, "A2", clip.start, clip.dur)) {
        clip.track = "A2";
        start = clip.start;
    }
    clip.start = round3(start);
    state.timeline.clips.push(clip);
    state.selected = clip.id;
    commit();
}

function addText() {
    const clip = makeClip("text", "T", state.time);
    clip.start = round3(freeStart(state.timeline, "T", clip.start, clip.dur));
    state.timeline.clips.push(clip);
    state.selected = clip.id;
    commit();
    setTimeout(() => $('#props [data-field="text"]')?.select(), 0);
}

// The selected clip if the playhead is inside it, otherwise the top clip under the playhead
function clipToSplit() {
    const t = state.time;
    const ok = (c) => c && t > c.start + MIN_DUR && t < clipEnd(c) - MIN_DUR;
    const sel = selectedClip();
    if (ok(sel)) return sel;
    return state.timeline.clips.filter((c) => isActive(c, t)).find(ok) || null;
}

function split() {
    const clip = clipToSplit();
    if (!clip) return toast("Move the playhead inside a clip to split it.", "warning");
    const right = splitClip(state.timeline, clip, state.time);
    if (right) {
        state.selected = right.id;
        commit();
    }
}

function removeSelected() {
    const clip = selectedClip();
    if (!clip) return;
    state.timeline.clips = state.timeline.clips.filter((c) => c.id !== clip.id);
    state.selected = null;
    commit();
}

function duplicateSelected() {
    const clip = selectedClip();
    if (!clip) return;
    const copy = structuredClone(clip);
    copy.id = newId();
    copy.start = round3(freeStart(state.timeline, clip.track, clipEnd(clip), clip.dur));
    state.timeline.clips.push(copy);
    state.selected = copy.id;
    commit();
}

function undo() {
    const snapshot = history.undo();
    if (snapshot) { state.timeline = snapshot; refreshAll(); scheduleSave(); }
}

function redo() {
    const snapshot = history.redo();
    if (snapshot) { state.timeline = snapshot; refreshAll(); scheduleSave(); }
}

// ---------------------------------------------------------------- properties panel

function slider(field, label, value, min, max, step, unit) {
    return `<label class="prop"><span>${label} <output>${value}${unit}</output></span>
            <input type="range" data-field="${field}" min="${min}" max="${max}" step="${step}" value="${value}"></label>`;
}

function numberInput(field, label, value, step = 0.1, min = 0) {
    return `<label class="prop prop-inline"><span>${label}</span>
            <input class="form-control form-control-sm" type="number" data-field="${field}" step="${step}" min="${min}" value="${value}"></label>`;
}

function renderProperties() {
    const panel = $("#props");
    const clip = selectedClip();
    if (!clip) {
        const total = duration(state.timeline);
        panel.innerHTML = `
            <h2 class="panel-title">Project</h2>
            <dl class="facts"><dt>Length</dt><dd>${formatTime(total)}</dd>
                <dt>Clips</dt><dd>${state.timeline.clips.length}</dd>
                <dt>Output</dt><dd>1280×720 · 30 fps · MP4</dd></dl>
            <h2 class="panel-title mt-4">Shortcuts</h2>
            <ul class="shortcuts">
                <li><kbd>Space</kbd> play / pause</li><li><kbd>S</kbd> split at playhead</li>
                <li><kbd>Del</kbd> delete clip</li><li><kbd>Ctrl</kbd>+<kbd>Z</kbd> / <kbd>Y</kbd> undo / redo</li>
                <li><kbd>T</kbd> add title</li><li><kbd>D</kbd> duplicate clip</li>
                <li><kbd>&larr;</kbd> <kbd>&rarr;</kbd> one frame (Shift: 1 s)</li>
                <li><kbd>Ctrl</kbd>+scroll zoom timeline</li></ul>`;
        return;
    }

    const asset = clip.assetId != null ? state.assets.get(clip.assetId) : null;
    const typeLabel = { video: "Video clip", image: "Image", audio: "Audio clip", text: "Title" }[clip.type];
    let html = `<h2 class="panel-title">${typeLabel} <span class="badge text-bg-secondary">${clip.track}</span></h2>`;
    if (asset) html += `<p class="small text-secondary text-truncate mb-2" title="${escapeHtml(asset.name)}">${escapeHtml(asset.name)}</p>`;

    if (clip.type === "text") {
        html += `<label class="prop"><span>Text</span>
                 <input class="form-control form-control-sm" data-field="text" maxlength="200" value="${escapeHtml(clip.text)}"></label>
                 <label class="prop prop-inline"><span>Colour</span>
                 <input class="form-control form-control-color form-control-sm" type="color" data-field="color" value="${clip.color}"></label>`;
        html += slider("size", "Size", Math.round(clip.size * 100), 2, 30, 1, "%");
    }
    if (clip.type === "text" || clip.track === "V2") {
        html += slider("x", "Horizontal", Math.round(clip.x * 100), 0, 100, 1, "%");
        html += slider("y", "Vertical", Math.round(clip.y * 100), 0, 100, 1, "%");
    }
    if (clip.track === "V2") html += slider("scale", "Size", Math.round(clip.scale * 100), 10, 100, 1, "%");
    if (hasMedia(clip)) html += slider("volume", "Volume", Math.round(clip.volume * 100), 0, 100, 1, "%");

    html += `<div class="prop-grid">
        ${numberInput("start", "Start (s)", clip.start, 0.01)}
        ${numberInput("dur", "Length (s)", clip.dur, 0.01, MIN_DUR)}
        ${numberInput("fadeIn", "Fade in (s)", clip.fadeIn)}
        ${numberInput("fadeOut", "Fade out (s)", clip.fadeOut)}
    </div>`;
    if (hasMedia(clip)) {
        html += `<p class="small text-secondary mt-2 mb-0">Uses ${formatTime(clip.in)} – ${formatTime(clip.in + clip.dur)}
                 of a ${formatTime(asset.duration)} file.</p>`;
    }
    html += `<div class="d-flex flex-wrap gap-2 mt-3">
        <button class="btn btn-sm btn-outline-light" data-action="split">Split</button>
        <button class="btn btn-sm btn-outline-light" data-action="duplicate">Duplicate</button>
        <button class="btn btn-sm btn-outline-danger" data-action="delete">Delete</button></div>`;
    panel.innerHTML = html;
}

// Apply one field from the properties panel to the selected clip
function applyField(clip, field, raw) {
    const value = parseFloat(raw);
    switch (field) {
        case "text": clip.text = raw.slice(0, 200); break;
        case "color": clip.color = raw; break;
        case "size": clip.size = value / 100; break;
        case "x": clip.x = value / 100; break;
        case "y": clip.y = value / 100; break;
        case "scale": clip.scale = value / 100; break;
        case "volume": clip.volume = value / 100; break;
        case "fadeIn": case "fadeOut":
            if (Number.isFinite(value)) { clip[field] = Math.max(0, value); clampFades(clip); }
            break;
        case "start": {
            if (!Number.isFinite(value)) return false;
            const start = round3(Math.max(0, value));
            if (overlaps(state.timeline, clip.track, start, clip.dur, clip.id)) {
                toast("That would overlap another clip on this track.", "warning");
                return false;
            }
            clip.start = start;
            break;
        }
        case "dur": {
            if (!Number.isFinite(value)) return false;
            const asset = state.assets.get(clip.assetId);
            const dur = round3(clamp(value, MIN_DUR, maxDuration(clip, asset)));
            if (overlaps(state.timeline, clip.track, clip.start, dur, clip.id)) {
                toast("That would overlap the next clip on this track.", "warning");
                return false;
            }
            clip.dur = dur;
            clampFades(clip);
            break;
        }
    }
    return true;
}

$("#props").addEventListener("input", (e) => {
    const field = e.target.dataset.field;
    const clip = selectedClip();
    if (!field || !clip || e.target.type === "number") return;   // numbers apply on change
    applyField(clip, field, e.target.value);
    const output = e.target.closest(".prop")?.querySelector("output");
    if (output) output.textContent = `${e.target.value}%`;
    timeline.render();
    preview.refresh();
    scheduleSave();
});

$("#props").addEventListener("change", (e) => {
    const field = e.target.dataset.field;
    const clip = selectedClip();
    if (!field || !clip) return;
    applyField(clip, field, e.target.value);
    commit();
});

$("#props").addEventListener("click", (e) => {
    const action = e.target.dataset.action;
    if (action === "split") split();
    if (action === "duplicate") duplicateSelected();
    if (action === "delete") removeSelected();
});

// ---------------------------------------------------------------- media library

function assetHtml(asset) {
    const icon = { video: "&#127909;", audio: "&#127925;", image: "&#128444;" }[asset.kind];
    const thumb = asset.thumb ? `<img src="${asset.thumb}" alt="" loading="lazy">` : `<span class="asset-icon">${icon}</span>`;
    const meta = asset.kind === "image" ? `Image · ${asset.width}×${asset.height}` :
        `${asset.kind === "video" ? "Video" : "Audio"} · ${formatTime(asset.duration, false)}`;
    return `<div class="asset" draggable="true" data-id="${asset.id}" title="Drag onto the timeline or click +">
        <div class="asset-thumb">${thumb}</div>
        <div class="asset-info"><div class="asset-name">${escapeHtml(asset.name)}</div><div class="asset-meta">${meta}</div></div>
        <div class="asset-actions">
            <button class="btn btn-sm btn-outline-light" data-action="add" title="Add at playhead">+</button>
            <button class="btn btn-sm btn-outline-danger" data-action="remove" title="Delete from library">&times;</button>
        </div></div>`;
}

function renderLibrary() {
    const list = $("#bin-list");
    const pending = [...list.querySelectorAll(".asset-uploading")];
    list.innerHTML = [...state.assets.values()].map(assetHtml).join("");
    pending.forEach((el) => list.prepend(el));
    $("#bin-empty").hidden = state.assets.size > 0 || pending.length > 0;
}

$("#bin-list").addEventListener("click", async (e) => {
    const item = e.target.closest(".asset");
    const action = e.target.dataset.action;
    if (!item || !action) return;
    const asset = state.assets.get(Number(item.dataset.id));
    if (action === "add") addAssetToTimeline(asset);
    if (action === "remove") {
        if (!confirm(`Delete “${asset.name}” from your library?`)) return;
        try {
            await request("DELETE", `/api/assets/${asset.id}`);
            state.assets.delete(asset.id);
            renderLibrary();
        } catch (error) {
            toast(error.message, "danger");
        }
    }
});

$("#bin-list").addEventListener("dragstart", (e) => {
    const item = e.target.closest(".asset");
    if (!item) return;
    timeline.draggingAsset = state.assets.get(Number(item.dataset.id));
    e.dataTransfer.setData("text/plain", item.dataset.id);
    e.dataTransfer.effectAllowed = "copy";
});
$("#bin-list").addEventListener("dragend", () => { timeline.draggingAsset = null; });

async function uploadFiles(files) {
    for (const file of files) {
        const row = document.createElement("div");
        row.className = "asset asset-uploading";
        row.innerHTML = `<div class="asset-info"><div class="asset-name">${escapeHtml(file.name)}</div>
            <div class="progress mt-1" style="height:4px"><div class="progress-bar" style="width:0%"></div></div>
            <div class="asset-meta">Uploading…</div></div>`;
        $("#bin-list").prepend(row);
        $("#bin-empty").hidden = true;
        const bar = row.querySelector(".progress-bar");
        const meta = row.querySelector(".asset-meta");
        try {
            const result = await upload(data.urls.upload, file, (p) => {
                bar.style.width = `${Math.round(p * 100)}%`;
                if (p >= 1) meta.textContent = "Processing…";
            });
            row.remove();
            // Newest first
            state.assets = new Map([[result.asset.id, result.asset], ...state.assets]);
            renderLibrary();
        } catch (error) {
            row.classList.add("asset-error");
            meta.textContent = error.message;
            setTimeout(() => { row.remove(); renderLibrary(); }, 7000);
        }
    }
}

$("#upload-input").addEventListener("change", (e) => {
    uploadFiles([...e.target.files]);
    e.target.value = "";
});
const bin = $("#bin");
bin.addEventListener("dragover", (e) => {
    if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); bin.classList.add("drop-target"); }
});
bin.addEventListener("dragleave", () => bin.classList.remove("drop-target"));
bin.addEventListener("drop", (e) => {
    bin.classList.remove("drop-target");
    if (e.dataTransfer.files.length) { e.preventDefault(); uploadFiles([...e.dataTransfer.files]); }
});

// ---------------------------------------------------------------- autosave

const save = { timer: null, saving: false, dirty: false, again: false };

function setSaveStatus(text, kind) {
    const el = $("#save-status");
    el.textContent = text;
    el.className = `save-status ${kind}`;
}

function scheduleSave() {
    save.dirty = true;
    setSaveStatus("Unsaved changes", "pending");
    clearTimeout(save.timer);
    save.timer = setTimeout(saveNow, 700);
}

async function saveNow() {
    clearTimeout(save.timer);
    if (save.saving) { save.again = true; return; }
    if (!save.dirty) return;
    save.saving = true;
    save.dirty = false;
    setSaveStatus("Saving…", "pending");
    try {
        await request("PUT", data.urls.save, { timeline: state.timeline });
        setSaveStatus("All changes saved", "ok");
    } catch (error) {
        save.dirty = true;
        setSaveStatus("Save failed", "error");
        toast(error.message, "danger");
    } finally {
        save.saving = false;
        if (save.again) { save.again = false; saveNow(); }
    }
}

window.addEventListener("beforeunload", (e) => {
    if (save.dirty || save.saving) { e.preventDefault(); e.returnValue = ""; }
});

// ---------------------------------------------------------------- export

let pollTimer = null;

function exportRowHtml(item) {
    const when = item.createdAt ? item.createdAt.slice(0, 16).replace("T", " ") : "";
    let status;
    if (item.status === "done") status = `<a class="btn btn-sm btn-primary" href="${item.download}">Download MP4</a>`;
    else if (item.status === "failed") status = `<span class="text-danger small" title="${escapeHtml(item.error || "")}">Failed</span>`;
    else {
        const pct = Math.round(item.progress * 100);
        status = `<div class="progress flex-grow-1" style="min-width:140px"><div class="progress-bar progress-bar-striped progress-bar-animated" style="width:${Math.max(pct, 3)}%">${item.status === "queued" ? "Queued" : pct + "%"}</div></div>`;
    }
    const remove = item.status === "done" || item.status === "failed"
        ? `<button class="btn btn-sm btn-outline-secondary" data-export-delete="${item.id}" title="Delete">&times;</button>` : "";
    return `<li class="list-group-item d-flex align-items-center gap-3">
        <span class="small text-secondary text-nowrap">${when} UTC · ${formatTime(item.duration || 0, false)}</span>
        <span class="flex-grow-1 d-flex justify-content-end">${status}</span>${remove}</li>
        ${item.status === "failed" && item.error ? `<li class="list-group-item small text-danger export-error">${escapeHtml(item.error.slice(-300))}</li>` : ""}`;
}

async function refreshExports() {
    try {
        const { exports } = await request("GET", data.urls.exports);
        $("#export-list").innerHTML = exports.length ? exports.map(exportRowHtml).join("")
            : `<li class="list-group-item text-secondary small">No exports yet.</li>`;
        const busy = exports.some((x) => x.status === "queued" || x.status === "running");
        $("#export-start").disabled = busy;
        clearTimeout(pollTimer);
        if (busy) pollTimer = setTimeout(refreshExports, 1000);
    } catch (error) {
        toast(error.message, "danger");
    }
}

$("#btn-export").addEventListener("click", () => {
    $("#export-summary").textContent = `${formatTime(duration(state.timeline))} · ${state.timeline.clips.length} clips · 1280×720 · 30 fps`;
    bootstrap.Modal.getOrCreateInstance($("#export-modal")).show();
    refreshExports();
});

$("#export-start").addEventListener("click", async () => {
    if (!state.timeline.clips.length) return toast("Add some clips before exporting.", "warning");
    $("#export-start").disabled = true;
    try {
        save.dirty = true;
        await saveNow();
        await request("POST", data.urls.export);
        refreshExports();
    } catch (error) {
        toast(error.message, "danger");
        $("#export-start").disabled = false;
    }
});

$("#export-list").addEventListener("click", async (e) => {
    const id = e.target.dataset.exportDelete;
    if (!id) return;
    try {
        await request("DELETE", `/api/export/${id}`);
        refreshExports();
    } catch (error) {
        toast(error.message, "danger");
    }
});

$("#export-modal").addEventListener("hidden.bs.modal", () => clearTimeout(pollTimer));

// ---------------------------------------------------------------- toolbar & keyboard

$("#btn-play").addEventListener("click", () => preview.toggle());
$("#btn-start").addEventListener("click", () => preview.seek(0));
$("#btn-end").addEventListener("click", () => preview.seek(duration(state.timeline)));
$("#btn-split").addEventListener("click", split);
$("#btn-delete").addEventListener("click", removeSelected);
$("#btn-undo").addEventListener("click", undo);
$("#btn-redo").addEventListener("click", redo);
$("#btn-add-text").addEventListener("click", addText);
$("#zoom").addEventListener("input", (e) => timeline.setZoom(Number(e.target.value), state.time));
$("#snap-toggle").addEventListener("change", (e) => { state.snap = e.target.checked; });

document.addEventListener("keydown", (e) => {
    const typing = e.target.closest?.("input, textarea, select, [contenteditable]");
    if (typing || e.altKey) return;
    const ctrl = e.ctrlKey || e.metaKey;
    const key = e.key.toLowerCase();
    if (ctrl && key === "z" && !e.shiftKey) { e.preventDefault(); undo(); }
    else if (ctrl && (key === "y" || (key === "z" && e.shiftKey))) { e.preventDefault(); redo(); }
    else if (ctrl && key === "s") { e.preventDefault(); save.dirty = true; saveNow(); }
    else if (ctrl) return;
    else if (key === " ") { e.preventDefault(); preview.toggle(); }
    else if (key === "s") split();
    else if (key === "t") addText();
    else if (key === "d") duplicateSelected();
    else if (key === "delete" || key === "backspace") { e.preventDefault(); removeSelected(); }
    else if (key === "arrowleft") { e.preventDefault(); preview.seek(state.time - (e.shiftKey ? 1 : 1 / 30)); }
    else if (key === "arrowright") { e.preventDefault(); preview.seek(state.time + (e.shiftKey ? 1 : 1 / 30)); }
    else if (key === "home") preview.seek(0);
    else if (key === "end") preview.seek(duration(state.timeline));
    else if (key === "escape") select(null);
});

window.addEventListener("resize", () => timeline.render());

// ---------------------------------------------------------------- start

if (!data.toolsOk) toast("ffmpeg was not found on the server: uploads and export won't work.", "danger");
renderLibrary();
refreshAll();
setSaveStatus("All changes saved", "ok");
preview.loadFont(data.fontUrl);
preview.seek(0);

// For automated browser checks
window.cutboard = { state, preview, timeline, commit };
