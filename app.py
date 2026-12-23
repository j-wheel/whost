import getpass
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, g, jsonify, request, send_file, send_from_directory
from PIL import Image, ImageOps

from auth import PIN_MAX, PIN_MIN, Auth, valid_pin

try:
	from waitress import serve
except ImportError:
	serve = None

BASE = Path(__file__).resolve().parent
LIBRARY = Path(os.environ.get("WHOST_LIBRARY", BASE / "library")).expanduser().resolve()
DATA = LIBRARY / ".whost"
THUMBS = DATA / "thumbs"
PREVIEWS = DATA / "previews"
TRASH = DATA / "trash"
META_FILE = DATA / "meta.json"
AUTH_FILE = Path(os.environ.get("WHOST_AUTH_FILE", DATA / "auth.json")).expanduser()
HOST = os.environ.get("WHOST_HOST", "0.0.0.0")
PORT = int(os.environ.get("WHOST_PORT", "8088"))
ALLOW = [ipaddress.ip_network(n.strip(), strict=False)
		for n in os.environ.get("WHOST_ALLOW", "192.168.1.0/24,127.0.0.0/8,::1/128").split(",") if n.strip()]
LOCAL_SUFFIXES = ".local,.lan,.home,.home.arpa,.internal,.localdomain"
HOSTNAMES = [h.strip().lower() for h in f"{LOCAL_SUFFIXES},{os.environ.get('WHOST_HOSTNAMES', '')}".split(",")
		if h.strip()]
SCAN_INTERVAL = float(os.environ.get("WHOST_SCAN_INTERVAL", "1.5"))
EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif", ".ico"}
THUMB_SIZE = 480
PREVIEW_SIZE = int(os.environ.get("WHOST_PREVIEW_SIZE", "2560"))
PREVIEW_MIN_BYTES = 1536 * 1024
ID_CHARS = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
COOKIE = "whost_session"
SESSION_DAYS = float(os.environ.get("WHOST_SESSION_DAYS", "30"))
SERVICE_FILE = BASE / "whost.service"
SERVICE_TEMPLATE = """[Unit]
Description=whost local image host
After=network-online.target
Wants=network-online.target

[Service]
User={user}
WorkingDirectory={base}
{env}
ExecStart={python} {app}
Restart=on-failure

IPAddressDeny=any
IPAddressAllow={ip_allow}

NoNewPrivileges=true
PrivateTmp=true
PrivateDevices=true
ProtectSystem=full
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=true
LockPersonality=true

[Install]
WantedBy=multi-user.target
"""

auth = Auth(AUTH_FILE, max_attempts=int(os.environ.get("WHOST_MAX_ATTEMPTS", "3")),
		lockout=int(os.environ.get("WHOST_LOCKOUT_SECONDS", "300")), session_ttl=int(SESSION_DAYS * 86400))

for folder in (LIBRARY, THUMBS, PREVIEWS, TRASH):
	folder.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, static_folder=str(BASE / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("WHOST_MAX_MB", "500")) * 1024 * 1024
LOGIN_HTML = (BASE / "static" / "login.html").read_text("utf-8")
CSP = ("default-src 'self'; img-src 'self' blob: data:; object-src 'none'; base-uri 'none'; form-action 'self'; "
		"frame-ancestors 'none'")

lock = threading.RLock()
warm_event = threading.Event()
state = {"version": 0, "signature": None, "items": {}}

def load_meta():
	try:
		state["items"] = json.loads(META_FILE.read_text("utf-8")).get("items", {})
	except (FileNotFoundError, ValueError):
		state["items"] = {}

def save_meta():
	tmp = META_FILE.with_suffix(".tmp")
	tmp.write_text(json.dumps({"items": state["items"]}, ensure_ascii=False, indent=1), "utf-8")
	os.replace(tmp, META_FILE)

def touch():
	state["version"] += 1
	save_meta()

def slug(text):
	text = re.sub(r"[^\w\s-]", "", text).strip()
	return re.sub(r"\s+", "-", text)[:80].strip("-")

def clean_album(text):
	parts = [slug(p) for p in re.split(r"[\\/]+", text or "")]
	return "/".join(p for p in parts if p)

def album_of(rel):
	parent = Path(rel).parent.as_posix()
	return "" if parent == "." else parent

def album_dir(album):
	path = (LIBRARY / clean_album(album)).resolve()
	if path != LIBRARY and LIBRARY not in path.parents:
		abort(400)
	return path

def unique_path(folder, stem, ext, current=None):
	candidate = folder / f"{stem}{ext}"
	n = 2
	while candidate.exists() and candidate != current:
		candidate = folder / f"{stem}-{n}{ext}"
		n += 1
	return candidate

def prune(folder):
	while folder != LIBRARY and LIBRARY in folder.parents:
		try:
			folder.rmdir()
		except OSError:
			return
		folder = folder.parent

def new_id():
	used = {v["id"] for v in state["items"].values()}
	while True:
		candidate = "".join(secrets.choice(ID_CHARS) for _ in range(7))
		if candidate not in used:
			return candidate

def drop_thumb(image_id):
	(THUMBS / f"{image_id}.webp").unlink(missing_ok=True)
	(PREVIEWS / f"{image_id}.webp").unlink(missing_ok=True)

def probe(path):
	try:
		with Image.open(path) as im:
			anim = path.suffix.lower() in (".png", ".webp") and getattr(im, "is_animated", False)
			return im.width, im.height, bool(anim)
	except Exception:
		return 0, 0, False

def walk_library():
	found = {}
	for root, dirs, files in os.walk(LIBRARY):
		dirs[:] = [d for d in dirs if not d.startswith(".")]
		for name in files:
			if name.startswith(".") or Path(name).suffix.lower() not in EXTS:
				continue
			full = Path(root) / name
			try:
				st = full.stat()
			except OSError:
				continue
			found[full.relative_to(LIBRARY).as_posix()] = (st.st_mtime, st.st_size)
	return found

def scan():
	with lock:
		found = walk_library()
		signature = hash(frozenset(found.items()))
		if signature == state["signature"]:
			return False
		items = state["items"]
		gone = {rel: items.pop(rel) for rel in list(items) if rel not in found}
		orphans = {(v.get("mtime"), v.get("size")): v for v in gone.values()}
		now = time.time()
		for rel, (mtime, size) in found.items():
			entry = items.get(rel)
			if entry is None:
				entry = orphans.pop((mtime, size), None) or {"id": new_id(), "title": Path(rel).stem, "added": now}
				items[rel] = entry
			if entry.get("mtime") != mtime or "w" not in entry:
				entry["w"], entry["h"], entry["anim"] = probe(LIBRARY / rel)
			entry["mtime"] = mtime
			entry["size"] = size
		for entry in orphans.values():
			drop_thumb(entry["id"])
		state["signature"] = signature
		touch()
		warm_event.set()
		return True

def find(image_id):
	for rel, entry in state["items"].items():
		if entry["id"] == image_id:
			return rel, entry
	abort(404)

def public(rel, entry):
	path = Path(rel)
	return {"id": entry["id"], "title": entry["title"], "album": album_of(rel), "file": path.name,
			"ext": path.suffix.lower(), "size": entry["size"], "added": entry["added"], "mtime": entry["mtime"],
			"w": entry.get("w", 0), "h": entry.get("h", 0), "v": int(entry["mtime"] * 1000)}

def make_webp(src, dst, box, quality):
	with Image.open(src) as original:
		original.draft("RGB", (box * 2, box * 2))
		img = ImageOps.exif_transpose(original)
		img.thumbnail((box, box))
		alpha = img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)
		img = img.convert("RGBA" if alpha else "RGB")
		tmp = dst.with_name(f"{dst.stem}.{secrets.token_hex(4)}.tmp")
		img.save(tmp, "WEBP", quality=quality, method=4)
	mtime = src.stat().st_mtime
	os.utime(tmp, (mtime, mtime))
	os.replace(tmp, dst)

def fresh(src, dst):
	try:
		return dst.stat().st_mtime == src.stat().st_mtime
	except FileNotFoundError:
		return False

def needs_preview(src, entry):
	if src.suffix.lower() in (".gif", ".ico") or entry.get("anim"):
		return False
	w, h = entry.get("w", 0), entry.get("h", 0)
	return not w or max(w, h) > PREVIEW_SIZE or entry.get("size", 0) > PREVIEW_MIN_BYTES

def ensure_thumb(image_id, src):
	dst = THUMBS / f"{image_id}.webp"
	if not fresh(src, dst):
		make_webp(src, dst, THUMB_SIZE, 82)
	return dst

def ensure_preview(image_id, src):
	dst = PREVIEWS / f"{image_id}.webp"
	if not fresh(src, dst):
		make_webp(src, dst, PREVIEW_SIZE, 85)
	return dst

def client_addr():
	try:
		addr = ipaddress.ip_address(request.remote_addr or "")
	except ValueError:
		return None
	return getattr(addr, "ipv4_mapped", None) or addr

def host_allowed(host):
	host = host.lower()
	if host.startswith("["):
		name = host[1:host.find("]")] if "]" in host else ""
	else:
		name = host.rsplit(":", 1)[0]
	name = name.rstrip(".")
	if not name:
		return False
	try:
		ipaddress.ip_address(name)
		return True
	except ValueError:
		pass
	if "." not in name:
		return True
	return any(name == h or (h.startswith(".") and name.endswith(h)) for h in HOSTNAMES)

def same_origin():
	origin = request.headers.get("Origin")
	if origin:
		return urlsplit(origin).netloc.lower() == request.host.lower()
	site = request.headers.get("Sec-Fetch-Site")
	return site in (None, "same-origin", "none")

def login_page(status=401):
	nonce = secrets.token_urlsafe(16)
	wait, left = auth.status(str(g.addr), g.addr.is_loopback)
	html = (LOGIN_HTML.replace("{{nonce}}", nonce).replace("{{wait}}", str(int(wait)))
			.replace("{{left}}", str(int(left))).replace("{{max}}", str(auth.max_attempts)))
	resp = app.response_class(html, status=status, mimetype="text/html")
	resp.headers["Cache-Control"] = "no-store"
	resp.headers["Content-Security-Policy"] = (f"default-src 'none'; script-src 'nonce-{nonce}'; "
			f"style-src 'nonce-{nonce}'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
			"frame-ancestors 'none'")
	return resp

@app.before_request
def guard():
	g.addr = addr = client_addr()
	if addr is None or not any(addr in net for net in ALLOW):
		abort(403)
	if not host_allowed(request.host):
		abort(421)
	if request.method not in ("GET", "HEAD", "OPTIONS") and not same_origin():
		abort(403)
	if request.endpoint == "login":
		return None
	if auth.check(request.cookies.get(COOKIE)):
		return None
	if request.method == "GET" and "text/html" in request.headers.get("Accept", ""):
		return login_page()
	return jsonify(error="auth"), 401

@app.after_request
def harden(resp):
	h = resp.headers
	h.setdefault("Content-Security-Policy", CSP)
	h.setdefault("X-Content-Type-Options", "nosniff")
	h.setdefault("X-Frame-Options", "DENY")
	h.setdefault("Referrer-Policy", "same-origin")
	h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
	h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
	if request.path.startswith("/api/"):
		h["Cache-Control"] = "no-store"
	elif resp.cache_control.public:
		resp.cache_control.public = False
		resp.cache_control.private = True
	return resp

@app.post("/api/login")
def login():
	body = request.get_json(silent=True) or {}
	pin = str(body.get("pin", ""))[:64]
	result, value = auth.login(str(g.addr), pin, g.addr.is_loopback)
	if result == "ok":
		resp = jsonify(ok=True)
		resp.set_cookie(COOKIE, value, max_age=int(SESSION_DAYS * 86400), httponly=True, samesite="Lax",
				secure=request.is_secure, path="/")
		return resp
	if result == "locked":
		resp = jsonify(error="locked", wait=value)
		resp.status_code = 429
		resp.headers["Retry-After"] = str(value)
		return resp
	return jsonify(error="wrong", left=value), 401

@app.post("/api/logout")
def logout():
	auth.logout(request.cookies.get(COOKIE))
	resp = jsonify(ok=True)
	resp.delete_cookie(COOKIE, path="/", httponly=True, samesite="Lax")
	return resp

@app.get("/")
@app.get("/i/<image_id>")
def index(image_id=None):
	return send_from_directory(app.static_folder, "index.html", max_age=0)

@app.get("/api/version")
def version():
	return jsonify(version=state["version"])

@app.get("/api/images")
def images():
	with lock:
		data = [public(rel, entry) for rel, entry in state["items"].items()]
		current = state["version"]
	data.sort(key=lambda x: (x["added"], x["mtime"]), reverse=True)
	albums = sorted({x["album"] for x in data}, key=str.lower)
	return jsonify(version=current, albums=albums, images=data)

@app.get("/f/<name>")
def original(name):
	with lock:
		rel, _ = find(name.split(".")[0])
	path = LIBRARY / rel
	if not path.exists():
		abort(404)
	return send_file(path, max_age=31536000 if request.args.get("v") else 0)

@app.get("/t/<image_id>")
def thumb(image_id):
	with lock:
		rel, _ = find(image_id)
	src = LIBRARY / rel
	if not src.exists():
		abort(404)
	try:
		dst = ensure_thumb(image_id, src)
	except Exception:
		return send_file(src, max_age=0)
	return send_file(dst, mimetype="image/webp", max_age=31536000)

@app.get("/p/<image_id>")
def preview(image_id):
	with lock:
		rel, entry = find(image_id)
		entry = dict(entry)
	src = LIBRARY / rel
	if not src.exists():
		abort(404)
	if not needs_preview(src, entry):
		return send_file(src, max_age=31536000)
	try:
		dst = ensure_preview(image_id, src)
	except Exception:
		return send_file(src, max_age=0)
	return send_file(dst, mimetype="image/webp", max_age=31536000)

@app.post("/api/upload")
def upload():
	folder = album_dir(request.form.get("album", "uploads"))
	added = []
	with lock:
		for f in request.files.getlist("files"):
			name = Path(f.filename or "image")
			ext = name.suffix.lower() or (mimetypes.guess_extension(f.mimetype or "") or "")
			if ext not in EXTS:
				continue
			folder.mkdir(parents=True, exist_ok=True)
			target = unique_path(folder, slug(name.stem) or "image", ext)
			f.save(target)
			added.append((target.relative_to(LIBRARY).as_posix(), name.stem.strip() or target.stem))
		scan()
		for rel, title in added:
			if rel in state["items"]:
				state["items"][rel]["title"] = title[:200]
		touch()
		result = [public(rel, state["items"][rel]) for rel, _ in added if rel in state["items"]]
	return jsonify(images=result)

@app.patch("/api/images/<image_id>")
def update(image_id):
	body = request.get_json(silent=True) or {}
	with lock:
		rel, entry = find(image_id)
		src = LIBRARY / rel
		title = str(body.get("title") or entry["title"]).strip()[:200] or entry["title"]
		album = clean_album(str(body["album"])) if "album" in body else album_of(rel)
		folder = album_dir(album)
		folder.mkdir(parents=True, exist_ok=True)
		target = unique_path(folder, slug(title) or image_id, src.suffix.lower(), src)
		if target != src:
			os.replace(src, target)
			state["items"][target.relative_to(LIBRARY).as_posix()] = state["items"].pop(rel)
			prune(src.parent)
		entry["title"] = title
		scan()
		touch()
		rel, entry = find(image_id)
		return jsonify(public(rel, entry))

@app.delete("/api/images/<image_id>")
def delete(image_id):
	with lock:
		rel, entry = find(image_id)
		src = LIBRARY / rel
		target = unique_path(TRASH, f"{int(time.time())}-{src.stem}", src.suffix)
		os.replace(src, target)
		state["items"].pop(rel)
		drop_thumb(entry["id"])
		prune(src.parent)
		scan()
		touch()
	return jsonify(ok=True)

def watcher():
	while True:
		try:
			scan()
		except Exception:
			app.logger.exception("scan failed")
		time.sleep(SCAN_INTERVAL)

def warmer():
	while True:
		warm_event.wait()
		warm_event.clear()
		with lock:
			todo = [(rel, dict(e)) for rel, e in state["items"].items()]
		for rel, entry in todo:
			src = LIBRARY / rel
			try:
				ensure_thumb(entry["id"], src)
				if needs_preview(src, entry):
					ensure_preview(entry["id"], src)
			except Exception:
				pass

def ask_pin():
	while True:
		pin = getpass.getpass(f"New PIN ({PIN_MIN}-{PIN_MAX} digits): ")
		if not valid_pin(pin):
			print(f"  must be {PIN_MIN}-{PIN_MAX} digits, numbers only")
		elif getpass.getpass("Repeat PIN: ") != pin:
			print("  PINs did not match")
		else:
			auth.set_pin(pin)
			print(f"PIN saved to {AUTH_FILE}. All devices were signed out.")
			return

def write_service():
	if SERVICE_FILE.exists():
		return
	env = {"WHOST_PORT": PORT, "WHOST_ALLOW": ",".join(map(str, ALLOW)),
			"WHOST_HOSTNAMES": os.environ.get("WHOST_HOSTNAMES", ""),
			"WHOST_LIBRARY": os.environ.get("WHOST_LIBRARY", ""), "WHOST_MAX_ATTEMPTS": auth.max_attempts,
			"WHOST_LOCKOUT_SECONDS": auth.lockout, "WHOST_SESSION_DAYS": f"{SESSION_DAYS:g}"}
	ip_allow = " ".join(["localhost"] + [str(n) for n in ALLOW if not n.is_loopback])
	SERVICE_FILE.write_text(SERVICE_TEMPLATE.format(user=getpass.getuser(), base=BASE, python=sys.executable,
			app=BASE / "app.py", ip_allow=ip_allow,
			env="\n".join(f"Environment={k}={v}" for k, v in env.items() if v != "")), "utf-8")
	print(f"whost: wrote default {SERVICE_FILE.name}, install with: sudo cp {SERVICE_FILE} /etc/systemd/system/")

def main():
	command = sys.argv[1] if len(sys.argv) > 1 else "serve"
	write_service()
	if command == "set-pin":
		ask_pin()
		return
	if command == "unlock":
		auth.unlock()
		print("Cleared all lockouts and failed attempts.")
		return
	if command != "serve":
		sys.exit("usage: app.py [serve | set-pin | unlock]")

	public = [str(n) for n in ALLOW if not (n.is_private or n.is_loopback)]
	if public:
		sys.exit(f"whost: refusing to start, WHOST_ALLOW contains public networks: {', '.join(public)}")
	if not auth.has_pin:
		if not (sys.stdin.isatty() and sys.stdout.isatty()):
			sys.exit(f"whost: no PIN set. Run `python {Path(__file__).name} set-pin` first.")
		print("whost: no PIN set yet.")
		ask_pin()

	load_meta()
	scan()
	threading.Thread(target=watcher, daemon=True).start()
	threading.Thread(target=warmer, daemon=True).start()
	print(f"whost: serving {LIBRARY} on http://{HOST}:{PORT} (allowed: {', '.join(map(str, ALLOW))})", flush=True)
	if serve:
		serve(app, host=HOST, port=PORT, threads=8)
	else:
		app.run(host=HOST, port=PORT, threaded=True)

if __name__ == "__main__":
	main()
