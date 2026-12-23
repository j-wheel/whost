# whost

Small image host to no longer rely on imgur. Drop images in, get links, browse them from any local device.

## Setup

```
pip install flask pillow waitress
python app.py set-pin
python app.py
```

Runs on port 8088. Images go in `library/` (or upload/paste/drag them in the browser). Subfolders show up as albums.

## Service

`whost.service` gets created on first run with your paths, user and current settings. Edit it if you want, it won't be overwritten (delete it to get a fresh one).

```
sudo cp whost.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now whost
```

## Commands

- `python app.py set-pin` - set or change the PIN (signs out all devices)
- `python app.py unlock` - clear lockouts after too many wrong PINs

## Config

Set as env vars (see `whost.service`):

- `WHOST_PORT` - default 8088
- `WHOST_ALLOW` - allowed networks, default `192.168.1.0/24,127.0.0.0/8,::1/128`
- `WHOST_HOSTNAMES` - extra hostnames/suffixes the site can be reached by
- `WHOST_LIBRARY` - image folder, default `./library`
- `WHOST_MAX_ATTEMPTS` / `WHOST_LOCKOUT_SECONDS` - wrong PIN limit and lockout time
- `WHOST_SESSION_DAYS` - how long a device stays signed in, default 30
