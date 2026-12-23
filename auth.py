import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

PIN_MIN, PIN_MAX = 4, 12
SCRYPT = {"n": 2**15, "r": 8, "p": 1}

def valid_pin(pin):
	return pin.isascii() and pin.isdigit() and PIN_MIN <= len(pin) <= PIN_MAX

def _hash_pin(pin, salt, n, r, p):
	return hashlib.scrypt(pin.encode(), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)

def _token_key(token):
	return hashlib.sha256(token.encode()).hexdigest()

class Auth:
	def __init__(self, path, *, max_attempts=3, lockout=300, lockout_max=86400, global_limit=10, global_window=3600,
			global_lockout=900, session_ttl=30 * 86400):
		self.path = Path(path)
		self.max_attempts = max_attempts
		self.lockout = lockout
		self.lockout_max = lockout_max
		self.global_limit = global_limit
		self.global_window = global_window
		self.global_lockout = global_lockout
		self.session_ttl = session_ttl
		self.lock = threading.Lock()
		self.data = {}
		self.mtime = None
		with self.lock:
			self._sync()

	def _sync(self):
		try:
			mtime = self.path.stat().st_mtime_ns
		except FileNotFoundError:
			mtime = None
		if mtime == self.mtime and self.data:
			return
		try:
			self.data = json.loads(self.path.read_text("utf-8"))
		except (FileNotFoundError, ValueError):
			self.data = {}
		for key, empty in (("sessions", {}), ("clients", {}), ("recent", []), ("global_until", 0)):
			self.data.setdefault(key, empty)
		self.mtime = mtime

	def _save(self):
		now = time.time()
		self.data["sessions"] = {k: s for k, s in self.data["sessions"].items() if s["expires"] > now}
		self.data["clients"] = {ip: c for ip, c in self.data["clients"].items()
				if c["fails"] or c["until"] > now or now - c["last"] < 86400}
		self.path.parent.mkdir(parents=True, exist_ok=True)
		tmp = self.path.with_name(f".{self.path.name}.{secrets.token_hex(4)}.tmp")
		fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
		with os.fdopen(fd, "w", encoding="utf-8") as f:
			json.dump(self.data, f, indent=1)
		os.replace(tmp, self.path)
		self.mtime = self.path.stat().st_mtime_ns

	@property
	def has_pin(self):
		with self.lock:
			self._sync()
			return "pin" in self.data

	def set_pin(self, pin):
		if not valid_pin(pin):
			raise ValueError(f"PIN must be {PIN_MIN}-{PIN_MAX} digits")
		salt = secrets.token_bytes(16)
		with self.lock:
			self._sync()
			self.data["pin"] = {"salt": salt.hex(), "hash": _hash_pin(pin, salt, **SCRYPT).hex(), **SCRYPT}
			self.data["sessions"] = {}
			self.data["clients"] = {}
			self.data["recent"] = []
			self.data["global_until"] = 0
			self._save()

	def _verify(self, pin):
		stored = self.data.get("pin")
		if not stored:
			return False
		digest = _hash_pin(pin[:64], bytes.fromhex(stored["salt"]), stored["n"], stored["r"], stored["p"])
		return hmac.compare_digest(digest, bytes.fromhex(stored["hash"])) and valid_pin(pin)

	def _client(self, ip):
		return self.data["clients"].setdefault(ip, {"fails": 0, "strikes": 0, "until": 0, "last": 0})

	def _wait(self, ip, now, exempt_global):
		c = self.data["clients"].get(ip)
		wait = c["until"] - now if c else 0
		if not exempt_global:
			wait = max(wait, self.data["global_until"] - now)
		return max(0, int(wait + 0.999))

	def status(self, ip, exempt_global=False):
		with self.lock:
			self._sync()
			now = time.time()
			c = self.data["clients"].get(ip)
			left = self.max_attempts - (c["fails"] if c else 0)
			return self._wait(ip, now, exempt_global), left

	def login(self, ip, pin, exempt_global=False):
		with self.lock:
			self._sync()
			now = time.time()
			wait = self._wait(ip, now, exempt_global)
			if wait:
				return "locked", wait

			if self._verify(pin):
				self.data["clients"].pop(ip, None)
				token = secrets.token_urlsafe(32)
				session = {"created": now, "expires": now + self.session_ttl, "ip": ip}
				self.data["sessions"][_token_key(token)] = session
				self._save()
				return "ok", token

			c = self._client(ip)
			if now - c["last"] > 86400:
				c["strikes"] = 0
			c["fails"] += 1
			c["last"] = now
			recent = [t for t in self.data["recent"] if now - t < self.global_window] + [now]
			self.data["recent"] = recent
			if len(recent) >= self.global_limit:
				self.data["global_until"] = now + self.global_lockout
				self.data["recent"] = []
			if c["fails"] >= self.max_attempts:
				c["strikes"] += 1
				c["fails"] = 0
				c["until"] = now + min(self.lockout * 2 ** (c["strikes"] - 1), self.lockout_max)
			self._save()
			wait = self._wait(ip, now, exempt_global)
			if wait:
				return "locked", wait
			return "wrong", self.max_attempts - c["fails"]

	def unlock(self):
		with self.lock:
			self._sync()
			self.data["clients"] = {}
			self.data["recent"] = []
			self.data["global_until"] = 0
			self._save()

	def check(self, token):
		if not token or len(token) > 128:
			return False
		with self.lock:
			self._sync()
			s = self.data["sessions"].get(_token_key(token))
			return bool(s) and s["expires"] > time.time()

	def logout(self, token):
		if not token:
			return
		with self.lock:
			self._sync()
			if self.data["sessions"].pop(_token_key(token), None):
				self._save()
