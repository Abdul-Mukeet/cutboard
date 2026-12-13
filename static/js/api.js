// Small wrappers around fetch that add the CSRF token and turn errors into exceptions.

const token = () => document.querySelector('meta[name="csrf-token"]').content;

export async function request(method, url, body) {
    const options = { method, headers: { "X-CSRF-Token": token() } };
    if (body !== undefined) {
        options.headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(body);
    }
    const response = await fetch(url, options);
    let data = {};
    try { data = await response.json(); } catch { /* not JSON */ }
    if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
    return data;
}

// Upload one file with a progress callback (fetch has no upload progress, so use XHR)
export function upload(url, file, onProgress) {
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        const form = new FormData();
        form.append("file", file);
        xhr.open("POST", url);
        xhr.setRequestHeader("X-CSRF-Token", token());
        xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
        xhr.onload = () => {
            let data = {};
            try { data = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
            if (xhr.status >= 200 && xhr.status < 300) resolve(data);
            else reject(new Error(data.error || `Upload failed (${xhr.status})`));
        };
        xhr.onerror = () => reject(new Error("Network error during upload."));
        xhr.send(form);
    });
}
