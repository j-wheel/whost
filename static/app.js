const $ = id => document.getElementById(id);

const grid = $("grid");
const albumsNav = $("albums");
const empty = $("empty");
const count = $("count");
const search = $("search");
const picker = $("picker");
const drop = $("drop");
const viewer = $("viewer");
const stage = $("stage");
const vimg = $("vimg");
const vtitle = $("vtitle");
const valbum = $("valbum");
const albumList = $("albumlist");
const vinfo = $("vinfo");
const zlevel = $("zlevel");
const download = $("download");
const prevBtn = $("prev");
const nextBtn = $("next");
const toastEl = $("toast");

let images = [];
let albums = [];
let version = -1;
let album = null;
let query = "";
let list = [];
let viewing = null;
let gestureLast = null;
let dragDepth = 0;
let toastTimer = 0;
const cards = new Map();
const pointers = new Map();
const view = { scale: 1, x: 0, y: 0, fit: 1, w: 0, h: 0 };

const byId = id => images.find(i => i.id === id);
const fileUrl = img => `/f/${img.id}${img.ext}?v=${img.v}`;
const previewUrl = img => `/p/${img.id}?v=${img.v}`;
const directUrl = img => `${location.origin}/f/${img.id}${img.ext}`;

async function api(url, options) {
	const res = await fetch(url, { credentials: "same-origin", ...options });
	if (res.status === 401) {
		location.reload();
		throw new Error("Signed out");
	}
	if (!res.ok) {
		throw new Error(`${res.status} ${res.statusText}`);
	}
	return res.json();
}

async function load() {
	const data = await api("/api/images");
	version = data.version;
	images = data.images;
	albums = data.albums;
	render();
	if (viewing) {
		syncViewer();
	}
}

async function poll() {
	if (!document.hidden) {
		try {
			const data = await api("/api/version");
			if (data.version !== version) {
				await load();
			}
		} catch {
		}
	}
	setTimeout(poll, 2000);
}

function toast(message, sticky) {
	toastEl.textContent = message;
	toastEl.hidden = false;
	clearTimeout(toastTimer);
	if (!sticky) {
		toastTimer = setTimeout(() => {
			toastEl.hidden = true;
		}, 2200);
	}
}

function formatSize(bytes) {
	const units = ["B", "KB", "MB", "GB"];
	let i = 0;
	while (bytes >= 1024 && i < units.length - 1) {
		bytes /= 1024;
		i++;
	}
	return `${bytes.toFixed(i ? 1 : 0)} ${units[i]}`;
}

function matches(img) {
	if (album !== null && img.album !== album) {
		return false;
	}
	const q = query.trim().toLowerCase();
	return !q || [img.title, img.file, img.album].some(s => s.toLowerCase().includes(q));
}

function render() {
	if (album !== null && !albums.includes(album)) {
		album = null;
	}
	renderAlbums();
	list = images.filter(matches);
	const alive = new Set(images.map(i => i.id));
	for (const id of cards.keys()) {
		if (!alive.has(id)) {
			cards.delete(id);
		}
	}
	grid.replaceChildren(...list.map(card));
	empty.hidden = list.length > 0;
	empty.textContent = images.length
			? "Nothing matches."
			: "No images yet. Drop files here, paste with Ctrl+V, or put them in the library folder.";
	count.textContent = `${list.length} image${list.length === 1 ? "" : "s"}`;
}

function renderAlbums() {
	const counts = new Map();
	for (const img of images) {
		counts.set(img.album, (counts.get(img.album) || 0) + 1);
	}
	const entries = [[null, "All", images.length], ...albums.map(a => [a, a || "unsorted", counts.get(a) || 0])];
	albumsNav.replaceChildren(...entries.map(([value, label, n]) => {
		const button = document.createElement("button");
		const em = document.createElement("em");
		button.className = value === album ? "chip on" : "chip";
		em.textContent = n;
		button.append(label, em);
		button.addEventListener("click", () => {
			album = value;
			render();
		});
		return button;
	}));
	albumsNav.hidden = albums.length === 0;
	albumList.replaceChildren(...albums.filter(Boolean)
			.map(a => Object.assign(document.createElement("option"), { value: a })));
}

function card(img) {
	let el = cards.get(img.id);
	if (!el) {
		el = document.createElement("a");
		el.className = "card";
		el.href = `/i/${img.id}`;
		el.innerHTML = `<div class="thumb"><img loading="lazy" decoding="async" alt="" draggable="false"></div>`
				+ `<div class="cap"></div>`;
		el.addEventListener("click", e => {
			if (e.button || e.ctrlKey || e.metaKey || e.shiftKey) {
				return;
			}
			e.preventDefault();
			openViewer(img.id, true);
		});
		cards.set(img.id, el);
	}
	const thumb = el.querySelector("img");
	const src = `/t/${img.id}?v=${img.v}`;
	if (thumb.getAttribute("src") !== src) {
		thumb.src = src;
	}
	const cap = el.querySelector(".cap");
	if (cap.textContent !== img.title) {
		cap.textContent = img.title;
	}
	el.title = img.title;
	return el;
}

function openViewer(id, push) {
	const img = byId(id);
	if (!img) {
		return;
	}
	if (!list.some(i => i.id === id)) {
		album = null;
		query = "";
		search.value = "";
		render();
	}
	viewing = id;
	if (push) {
		history.pushState({ viewer: true }, "", `/i/${id}`);
	}
	viewer.hidden = false;
	document.body.classList.add("lock");
	show(img);
}

function show(img) {
	if (document.activeElement !== vtitle) {
		vtitle.value = img.title;
	}
	if (document.activeElement !== valbum) {
		valbum.value = img.album;
	}
	document.title = `${img.title} · whost`;
	download.href = fileUrl(img);
	download.download = img.file;
	prevBtn.hidden = nextBtn.hidden = list.length < 2;
	const key = `${img.id}:${img.v}`;
	if (vimg.dataset.key !== key) {
		const gif = img.ext === ".gif";
		vimg.dataset.key = key;
		vimg.dataset.full = gif ? "1" : "";
		view.w = view.h = 0;
		vimg.style.visibility = "hidden";
		vinfo.textContent = "";
		vimg.src = gif ? fileUrl(img) : previewUrl(img);
	} else {
		info(img);
	}
}

function sizeImage() {
	vimg.style.width = `${view.w}px`;
	vimg.style.height = `${view.h}px`;
}

function maybeLoadFull() {
	if (vimg.dataset.full || !view.w || !vimg.naturalWidth) {
		return;
	}
	if (vimg.naturalWidth >= view.w) {
		vimg.dataset.full = "1";
		return;
	}
	if (view.scale * view.w * (window.devicePixelRatio || 1) <= vimg.naturalWidth * 1.1) {
		return;
	}
	const img = byId(viewing);
	if (!img) {
		return;
	}
	vimg.dataset.full = "1";
	const key = vimg.dataset.key;
	const full = new Image();
	full.decoding = "async";
	full.src = fileUrl(img);
	full.decode().then(() => {
		if (vimg.dataset.key === key) {
			vimg.src = full.src;
		}
	}, () => {
	});
}

function info(img) {
	vinfo.textContent = [view.w ? `${view.w} × ${view.h}` : "", formatSize(img.size),
			new Date(img.added * 1000).toLocaleDateString()].filter(Boolean).join("  ·  ");
}

function closeViewer(navigate) {
	if (viewer.hidden) {
		return;
	}
	viewer.hidden = true;
	viewing = null;
	vimg.removeAttribute("src");
	delete vimg.dataset.key;
	delete vimg.dataset.full;
	view.w = view.h = 0;
	document.body.classList.remove("lock");
	document.title = "whost";
	if (navigate) {
		if (history.state && history.state.viewer) {
			history.back();
		} else {
			history.replaceState(null, "", "/");
		}
	}
}

function syncViewer() {
	const img = byId(viewing);
	if (img) {
		show(img);
	} else {
		closeViewer(true);
	}
}

function route() {
	const m = location.pathname.match(/^\/i\/([\w-]+)/);
	if (m && byId(m[1])) {
		openViewer(m[1], false);
	} else {
		closeViewer(false);
		if (m) {
			history.replaceState(null, "", "/");
		}
	}
}

function step(delta) {
	if (!list.length) {
		return;
	}
	const i = list.findIndex(x => x.id === viewing);
	const next = list[(i + delta + list.length) % list.length];
	viewing = next.id;
	history.replaceState(history.state, "", `/i/${next.id}`);
	show(next);
}

function applyView() {
	vimg.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale})`;
	vimg.classList.toggle("pixel", view.scale >= 3);
	zlevel.textContent = `${Math.round(view.scale * 100)}%`;
	maybeLoadFull();
}

function fitView() {
	if (!view.w) {
		return;
	}
	const r = stage.getBoundingClientRect();
	view.fit = Math.min(r.width / view.w, r.height / view.h, 1);
	view.scale = view.fit;
	view.x = (r.width - view.w * view.scale) / 2;
	view.y = (r.height - view.h * view.scale) / 2;
	applyView();
}

function zoomAt(factor, cx, cy) {
	if (!view.w) {
		return;
	}
	const scale = Math.min(Math.max(view.scale * factor, view.fit / 2), Math.max(32, view.fit * 8));
	const k = scale / view.scale;
	view.x = cx - (cx - view.x) * k;
	view.y = cy - (cy - view.y) * k;
	view.scale = scale;
	applyView();
}

function zoomCenter(factor) {
	const r = stage.getBoundingClientRect();
	zoomAt(factor, r.width / 2, r.height / 2);
}

function toggleZoom(cx, cy) {
	if (Math.abs(view.scale - view.fit) > 0.001) {
		return fitView();
	}
	zoomAt((view.fit < 1 ? 1 : 2) / view.scale, cx, cy);
}

function gesture() {
	const p = [...pointers.values()];
	const x = p.reduce((s, q) => s + q.x, 0) / p.length;
	const y = p.reduce((s, q) => s + q.y, 0) / p.length;
	const d = p.length > 1 ? Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y) : 0;
	return { n: p.length, x, y, d };
}

function endPointer(e) {
	pointers.delete(e.pointerId);
	gestureLast = pointers.size ? gesture() : null;
	if (!pointers.size) {
		stage.classList.remove("dragging");
	}
}

async function save(id, fields) {
	try {
		await api(`/api/images/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" },
				body: JSON.stringify(fields) });
		toast("Saved");
	} catch (err) {
		toast(`Save failed: ${err.message}`);
	}
	await load();
}

async function removeCurrent() {
	const img = byId(viewing);
	if (!img || !confirm(`Delete "${img.title}"?`)) {
		return;
	}
	const i = list.findIndex(x => x.id === img.id);
	const next = list[i + 1] || list[i - 1];
	try {
		await api(`/api/images/${img.id}`, { method: "DELETE" });
		toast("Moved to trash");
	} catch (err) {
		toast(`Delete failed: ${err.message}`);
		return;
	}
	if (next && next.id !== img.id) {
		viewing = next.id;
		history.replaceState(history.state, "", `/i/${next.id}`);
	} else {
		closeViewer(true);
	}
	await load();
}

async function copy(text) {
	try {
		await navigator.clipboard.writeText(text);
	} catch {
		const area = document.createElement("textarea");
		area.value = text;
		area.style.position = "fixed";
		area.style.opacity = "0";
		document.body.append(area);
		area.select();
		document.execCommand("copy");
		area.remove();
	}
	toast("Link copied");
}

async function upload(files) {
	files = [...files].filter(f => f.type.startsWith("image/"));
	if (!files.length) {
		return;
	}
	const form = new FormData();
	form.append("album", album === null ? "uploads" : album);
	for (const f of files) {
		form.append("files", f, f.name || "pasted.png");
	}
	toast(`Uploading ${files.length}…`, true);
	try {
		const res = await api("/api/upload", { method: "POST", body: form });
		toast(`Uploaded ${res.images.length}`);
	} catch (err) {
		toast(`Upload failed: ${err.message}`);
	}
	await load();
}

vimg.addEventListener("load", () => {
	const img = byId(viewing);
	const nw = vimg.naturalWidth, nh = vimg.naturalHeight;
	if (!nw || !nh) {
		return;
	}
	if (!view.w) {
		let w = (img && img.w) || nw, h = (img && img.h) || nh;
		const r = nw / nh;
		if (Math.abs(h / w - r) < Math.abs(w / h - r)) {
			[w, h] = [h, w];
		}
		if (Math.abs(w / h - r) > r * 0.02) {
			w = nw;
			h = nh;
		}
		view.w = w;
		view.h = h;
		sizeImage();
		fitView();
		vimg.style.visibility = "visible";
	} else if (vimg.dataset.full && nw !== view.w) {
		view.scale *= view.w / nw;
		view.w = nw;
		view.h = nh;
		sizeImage();
		applyView();
	}
	if (img) {
		info(img);
	}
	maybeLoadFull();
});

stage.addEventListener("wheel", e => {
	e.preventDefault();
	const r = stage.getBoundingClientRect();
	const delta = e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY;
	const factor = Math.exp(-Math.max(-300, Math.min(300, delta)) * 0.0015);
	zoomAt(factor, e.clientX - r.left, e.clientY - r.top);
}, { passive: false });

stage.addEventListener("pointerdown", e => {
	if (e.target.closest(".nav")) {
		return;
	}
	stage.setPointerCapture(e.pointerId);
	pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
	gestureLast = gesture();
	stage.classList.add("dragging");
});

stage.addEventListener("pointermove", e => {
	if (!pointers.has(e.pointerId)) {
		return;
	}
	pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
	const g = gesture();
	if (gestureLast && g.n === gestureLast.n) {
		if (g.n > 1 && gestureLast.d > 0) {
			const r = stage.getBoundingClientRect();
			zoomAt(g.d / gestureLast.d, g.x - r.left, g.y - r.top);
		}
		view.x += g.x - gestureLast.x;
		view.y += g.y - gestureLast.y;
		applyView();
	}
	gestureLast = g;
});

stage.addEventListener("pointerup", endPointer);
stage.addEventListener("pointercancel", endPointer);

stage.addEventListener("dblclick", e => {
	if (e.target.closest(".nav")) {
		return;
	}
	const r = stage.getBoundingClientRect();
	toggleZoom(e.clientX - r.left, e.clientY - r.top);
});

window.addEventListener("resize", () => {
	if (!viewer.hidden && Math.abs(view.scale - view.fit) < 0.001) {
		fitView();
	}
});

$("zin").addEventListener("click", () => zoomCenter(1.25));
$("zout").addEventListener("click", () => zoomCenter(0.8));
zlevel.addEventListener("click", () => {
	const r = stage.getBoundingClientRect();
	toggleZoom(r.width / 2, r.height / 2);
});
$("close").addEventListener("click", () => closeViewer(true));
$("del").addEventListener("click", removeCurrent);
$("copy").addEventListener("click", () => {
	const img = byId(viewing);
	if (img) {
		copy(directUrl(img));
	}
});
$("signout").addEventListener("click", async () => {
	try {
		await fetch("/api/logout", { method: "POST", credentials: "same-origin" });
	} catch {
	}
	location.replace("/");
});
prevBtn.addEventListener("click", () => step(-1));
nextBtn.addEventListener("click", () => step(1));

vtitle.addEventListener("change", () => {
	const img = byId(viewing);
	if (!img) {
		return;
	}
	const title = vtitle.value.trim();
	if (!title) {
		vtitle.value = img.title;
		return;
	}
	if (title !== img.title) {
		save(img.id, { title });
	}
});

valbum.addEventListener("change", () => {
	const img = byId(viewing);
	if (!img) {
		return;
	}
	const value = valbum.value.trim();
	if (value !== img.album) {
		save(img.id, { album: value });
	}
});

document.addEventListener("keydown", e => {
	if (e.target === vtitle || e.target === valbum) {
		if (e.key === "Enter") {
			e.target.blur();
		}
		if (e.key === "Escape") {
			const img = byId(viewing);
			if (img) {
				e.target.value = e.target === vtitle ? img.title : img.album;
			}
			e.target.blur();
		}
		return;
	}
	if (e.ctrlKey || e.metaKey || e.altKey) {
		return;
	}
	if (viewer.hidden) {
		if (e.key === "/" && document.activeElement !== search) {
			e.preventDefault();
			search.focus();
		}
		return;
	}
	const actions = { Escape: () => closeViewer(true), ArrowLeft: () => step(-1), ArrowRight: () => step(1),
			"+": () => zoomCenter(1.25), "=": () => zoomCenter(1.25), "-": () => zoomCenter(0.8),
			"0": () => toggleZoom(stage.clientWidth / 2, stage.clientHeight / 2), Delete: removeCurrent };
	const action = actions[e.key];
	if (action) {
		e.preventDefault();
		action();
	}
});

search.addEventListener("input", () => {
	query = search.value;
	render();
});

picker.addEventListener("change", () => {
	upload(picker.files);
	picker.value = "";
});

const hasFiles = e => [...((e.dataTransfer && e.dataTransfer.types) || [])].includes("Files");

window.addEventListener("dragenter", e => {
	if (!hasFiles(e)) {
		return;
	}
	e.preventDefault();
	dragDepth++;
	drop.hidden = false;
});

window.addEventListener("dragover", e => {
	if (hasFiles(e)) {
		e.preventDefault();
	}
});

window.addEventListener("dragleave", e => {
	if (!hasFiles(e)) {
		return;
	}
	dragDepth = Math.max(0, dragDepth - 1);
	if (!dragDepth) {
		drop.hidden = true;
	}
});

window.addEventListener("drop", e => {
	if (!hasFiles(e)) {
		return;
	}
	e.preventDefault();
	dragDepth = 0;
	drop.hidden = true;
	upload(e.dataTransfer.files);
});

document.addEventListener("paste", e => {
	const files = [...((e.clipboardData && e.clipboardData.files) || [])];
	if (!files.length) {
		return;
	}
	e.preventDefault();
	upload(files);
});

window.addEventListener("popstate", route);

load().then(route).catch(err => toast(`Failed to load: ${err.message}`, true)).finally(() => setTimeout(poll, 2000));
