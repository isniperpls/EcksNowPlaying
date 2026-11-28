import asyncio
import json
import os
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pystray
from PIL import Image, ImageDraw

try:
    import obsws_python as obs
    HAS_OBSWS = True
except ImportError:
    HAS_OBSWS = False

try:
    from winsdk.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as MediaManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )
    HAS_WINSDK = True
except ImportError:
    HAS_WINSDK = False

try:
    import numpy as np
    import pyaudiowpatch as pyaudio
    HAS_WASAPI = True
except ImportError:
    HAS_WASAPI = False

HOST = "127.0.0.1"
PORT = 8765


def get_bundle_dir() -> str:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


def get_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


BUNDLE_DIR = get_bundle_dir()
APP_DIR = get_app_dir()
SKINS_DIR = os.path.join(APP_DIR, "skins")
CONFIG_PATH = os.path.join(APP_DIR, "config.json")


class AppState:
    def __init__(self):
        self._lock = threading.Lock()
        self.skins = []
        self.config = {
            "active_skin": "wmp",
            "audio_device": "",
            "obs": {
                "host": "127.0.0.1",
                "port": 4455,
                "password": "",
                "scene_map": {},
            },
        }
        self.obs_connected = False
        self.obs_error = "Not started"
        self.obs_scenes = []
        self.audio_devices = []
        self.audio_status = "Initializing..."
        self.fft_bins = []
        self.track = {
            "title": "",
            "artist": "",
            "isPlaying": False,
            "progressMs": 0,
            "durationMs": 0,
        }
        self._load_config()
        self.discover_skins()

    def _load_config(self):
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        self.config.update(loaded)
                        if "obs" not in self.config:
                            self.config["obs"] = {"host": "127.0.0.1", "port": 4455, "password": "", "scene_map": {}}
            except Exception:
                pass
        else:
            self._save_config()

    def _save_config(self):
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2)
        except Exception:
            pass

    def discover_skins(self):
        os.makedirs(SKINS_DIR, exist_ok=True)
        found = []
        for entry in sorted(os.listdir(SKINS_DIR)):
            folder = os.path.join(SKINS_DIR, entry)
            index_file = os.path.join(folder, "index.html")
            if not os.path.isdir(folder) or not os.path.exists(index_file):
                continue

            manifest_file = os.path.join(folder, "skin.json")
            meta = {
                "id": entry,
                "name": entry.replace("_", " ").replace("-", " ").title(),
                "author": "Community",
                "width": 450,
                "height": 280,
            }
            if os.path.exists(manifest_file):
                try:
                    with open(manifest_file, "r", encoding="utf-8") as f:
                        user_meta = json.load(f)
                        meta.update(user_meta)
                        meta["id"] = entry
                except Exception:
                    pass
            found.append(meta)

        with self._lock:
            self.skins = found
            valid_ids = [s["id"] for s in found]
            if valid_ids and self.config.get("active_skin") not in valid_ids:
                self.config["active_skin"] = valid_ids[0]
                self._save_config()

    def set_active_skin(self, skin_id: str):
        with self._lock:
            valid_ids = [s["id"] for s in self.skins]
            if skin_id in valid_ids and self.config.get("active_skin") != skin_id:
                self.config["active_skin"] = skin_id
                self._save_config()

    def on_obs_scene_changed(self, scene_name: str):
        with self._lock:
            scene_map = self.config.get("obs", {}).get("scene_map", {})
            target_skin = scene_map.get(scene_name)
            valid_ids = [s["id"] for s in self.skins]
            if target_skin and target_skin in valid_ids:
                self.config["active_skin"] = target_skin
                self._save_config()


state = AppState()
obs_reconnect_event = threading.Event()
audio_reconnect_event = threading.Event()
tray_icon_ref = None


# ---------------------------------------------------------
# Track Metadata Poller (Tuna -> Windows SMTC -> Snip_*.txt)
# ---------------------------------------------------------
def read_snip_files():
    track_path = os.path.join(APP_DIR, "Snip_Track.txt")
    if not os.path.exists(track_path):
        return None
    try:
        with open(track_path, "r", encoding="utf-8") as f:
            title = f.read().strip()
        if not title or title.lower() == "no song playing":
            return {"title": "", "artist": "", "isPlaying": False, "progressMs": 0, "durationMs": 0}

        artist = ""
        artist_path = os.path.join(APP_DIR, "Snip_Artist.txt")
        if os.path.exists(artist_path):
            with open(artist_path, "r", encoding="utf-8") as f:
                artist = f.read().strip()

        return {"title": title, "artist": artist, "isPlaying": True, "progressMs": 0, "durationMs": 0}
    except Exception:
        return None


def poll_tuna():
    try:
        req = urllib.request.urlopen("http://127.0.0.1:1608/", timeout=0.4)
        data = json.loads(req.read().decode("utf-8"))
        playing = data.get("status") == "playing"
        artists = data.get("artists")
        artist = ", ".join(artists) if isinstance(artists, list) else (data.get("artist") or "")
        return {
            "title": data.get("title") or "",
            "artist": artist,
            "isPlaying": playing,
            "progressMs": int(data.get("progress") or 0),
            "durationMs": int(data.get("duration") or 0),
        }
    except Exception:
        return None


_smtc_anchor = {
    "key": "",
    "raw_pos_ms": -1,
    "anchor_pos_ms": 0,
    "anchor_mono": 0.0,
}


async def poll_windows_smtc():
    if not HAS_WINSDK:
        return None
    try:
        manager = await MediaManager.request_async()
        sessions = list(manager.get_sessions())
        if not sessions:
            _smtc_anchor["key"] = ""
            return {"title": "", "artist": "", "isPlaying": False, "progressMs": 0, "durationMs": 0, "source": "smtc"}

        # Prefer whichever session is actively PLAYING (so a paused browser tab doesn't block Spotify)
        chosen = None
        for s in sessions:
            pb = s.get_playback_info()
            if pb and pb.playback_status == PlaybackStatus.PLAYING:
                chosen = s
                break

        if chosen is None:
            chosen = manager.get_current_session() or sessions[0]

        info = await chosen.try_get_media_properties_async()
        playback = chosen.get_playback_info()
        timeline = chosen.get_timeline_properties()

        title = (info.title or "").strip()
        artist = (info.artist or "").strip()
        is_playing = playback.playback_status == PlaybackStatus.PLAYING
        raw_pos_ms = int(timeline.position.total_seconds() * 1000) if timeline and timeline.position else 0
        duration_ms = int(timeline.end_time.total_seconds() * 1000) if timeline and timeline.end_time else 0

        now_mono = time.monotonic()
        track_key = f"{title}|{artist}|{duration_ms}"

        # Re-anchor only when track changes, playback starts, or SMTC reports a new timeline position
        if track_key != _smtc_anchor["key"] or raw_pos_ms != _smtc_anchor["raw_pos_ms"]:
            _smtc_anchor["key"] = track_key
            _smtc_anchor["raw_pos_ms"] = raw_pos_ms
            _smtc_anchor["anchor_pos_ms"] = raw_pos_ms
            _smtc_anchor["anchor_mono"] = now_mono
            effective_pos_ms = raw_pos_ms
        elif is_playing:
            effective_pos_ms = _smtc_anchor["anchor_pos_ms"] + int((now_mono - _smtc_anchor["anchor_mono"]) * 1000)
        else:
            _smtc_anchor["anchor_mono"] = now_mono
            effective_pos_ms = _smtc_anchor["anchor_pos_ms"]

        if duration_ms > 0:
            effective_pos_ms = min(duration_ms, max(0, effective_pos_ms))

        return {
            "title": title,
            "artist": artist,
            "isPlaying": is_playing,
            "progressMs": max(0, effective_pos_ms),
            "durationMs": max(0, duration_ms),
            "source": "smtc",
        }
    except Exception:
        return None


def metadata_worker():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    while True:
        track = poll_tuna()
        if track is not None:
            track["source"] = "tuna"
        else:
            track = loop.run_until_complete(poll_windows_smtc())
        if track is None:
            track = read_snip_files()
            if track is not None:
                track["source"] = "snip"
        if track is None:
            track = {"title": "", "artist": "", "isPlaying": False, "progressMs": 0, "durationMs": 0, "source": "none"}

        with state._lock:
            state.track = track
        time.sleep(1.0)


# ---------------------------------------------------------
# OBS WebSocket v5 Background Manager
# ---------------------------------------------------------
def obs_worker():
    if not HAS_OBSWS:
        with state._lock:
            state.obs_connected = False
            state.obs_error = "obsws-python missing from build"
        return

    while True:
        obs_reconnect_event.clear()
        with state._lock:
            obs_cfg = dict(state.config.get("obs", {}))

        configured_host = obs_cfg.get("host", "127.0.0.1").strip() or "127.0.0.1"
        port = int(obs_cfg.get("port", 4455))
        password = obs_cfg.get("password", "")

        # Try configured host first, then fallback between 127.0.0.1 and localhost (IPv4/IPv6)
        candidate_hosts = [configured_host]
        if configured_host == "127.0.0.1":
            candidate_hosts.append("localhost")
        elif configured_host == "localhost":
            candidate_hosts.append("127.0.0.1")

        req_client = None
        evt_client = None
        active_host = None
        last_err = "Connection failed"

        for candidate in candidate_hosts:
            try:
                req_client = obs.ReqClient(host=candidate, port=port, password=password, timeout=3)
                active_host = candidate
                break
            except Exception as e:
                last_err = str(e)
                req_client = None

        if not req_client:
            with state._lock:
                state.obs_connected = False
                state.obs_error = last_err
            obs_reconnect_event.wait(4.0)
            continue

        try:
            scene_resp = req_client.get_scene_list()
            scenes = [s["sceneName"] for s in reversed(scene_resp.scenes)]
            current_scene = scene_resp.current_program_scene_name

            with state._lock:
                state.obs_connected = True
                state.obs_error = ""
                state.obs_scenes = scenes
            if current_scene:
                state.on_obs_scene_changed(current_scene)

            evt_client = obs.EventClient(host=active_host, port=port, password=password)

            def on_current_program_scene_changed(data):
                state.on_obs_scene_changed(data.scene_name)
                if tray_icon_ref:
                    tray_icon_ref.update_menu()

            evt_client.callback.register(on_current_program_scene_changed)

            while not obs_reconnect_event.is_set():
                req_client.get_version()
                obs_reconnect_event.wait(3.0)

        except Exception as e:
            with state._lock:
                state.obs_connected = False
                state.obs_error = str(e)
        finally:
            try:
                if evt_client:
                    evt_client.disconnect()
                if req_client:
                    req_client.disconnect()
            except Exception:
                pass

        obs_reconnect_event.wait(4.0)


# ---------------------------------------------------------
# Native Windows WASAPI Loopback FFT Worker (No VB-Cable)
# ---------------------------------------------------------
def list_loopback_devices(p_audio) -> list:
    devices = []
    try:
        wasapi_info = p_audio.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_out_idx = wasapi_info.get("defaultOutputDevice", -1)
        default_out_name = ""
        if default_out_idx >= 0:
            default_out_name = p_audio.get_device_info_by_index(default_out_idx).get("name", "")

        for loopback in p_audio.get_loopback_device_info_generator():
            name = loopback.get("name", "")
            clean_name = name.replace(" [Loopback]", "").strip()
            is_default = bool(default_out_name and default_out_name in name)
            devices.append({
                "index": loopback["index"],
                "name": clean_name,
                "full_name": name,
                "is_default": is_default,
                "rate": int(loopback.get("defaultSampleRate", 48000)),
                "channels": int(loopback.get("maxInputChannels", 2)),
            })
    except Exception:
        pass
    return devices


def audio_worker():
    if not HAS_WASAPI:
        with state._lock:
            state.audio_status = "WASAPI unavailable (install pyaudiowpatch + numpy)"
        return

    NUM_BINS = 64
    CHUNK = 1024

    while True:
        audio_reconnect_event.clear()
        p = None
        stream = None

        try:
            p = pyaudio.PyAudio()
            devices = list_loopback_devices(p)
            with state._lock:
                state.audio_devices = [d["name"] for d in devices]
                preferred = state.config.get("audio_device", "").strip()

            if not devices:
                with state._lock:
                    state.audio_status = "No playback devices found"
                    state.fft_bins = []
                audio_reconnect_event.wait(4.0)
                continue

            chosen = None
            if preferred:
                chosen = next((d for d in devices if d["name"] == preferred), None)
            if chosen is None:
                chosen = next((d for d in devices if d["is_default"]), devices[0])

            rate = chosen["rate"]
            channels = max(1, chosen["channels"])

            # Precompute 64 logarithmic frequency bin edges (25 Hz -> 16 kHz)
            freqs = np.fft.rfftfreq(CHUNK, d=1.0 / rate)
            edges = np.geomspace(25.0, min(16000.0, rate / 2.0), NUM_BINS + 1)
            bin_slices = []
            for i in range(NUM_BINS):
                idx = np.where((freqs >= edges[i]) & (freqs < edges[i + 1]))[0]
                if len(idx) == 0:
                    nearest = int(np.argmin(np.abs(freqs - edges[i])))
                    idx = np.array([nearest])
                bin_slices.append(idx)

            window = np.hanning(CHUNK).astype(np.float32)
            smoothed = np.zeros(NUM_BINS, dtype=np.float32)
            agc_peak = 0.05  # Adaptive reference peak so low Windows volume still drives full bars

            stream = p.open(
                format=pyaudio.paFloat32,
                channels=channels,
                rate=rate,
                input=True,
                input_device_index=chosen["index"],
                frames_per_buffer=CHUNK,
            )

            with state._lock:
                state.audio_status = f"WASAPI: {chosen['name']}"

            while not audio_reconnect_event.is_set():
                raw = stream.read(CHUNK, exception_on_overflow=False)
                samples = np.frombuffer(raw, dtype=np.float32)
                if channels > 1:
                    samples = samples.reshape(-1, channels).mean(axis=1)

                if len(samples) < CHUNK:
                    continue

                # Silence gate (lowered so quiet listening levels still register)
                rms = float(np.sqrt(np.mean(samples * samples)))
                if rms < 1e-6:
                    smoothed *= 0.72
                    with state._lock:
                        state.fft_bins = [int(v) for v in smoothed]
                    continue

                # Normalize incoming frame against a slowly decaying peak envelope (AGC)
                frame_peak = float(np.max(np.abs(samples)))
                if frame_peak > agc_peak:
                    agc_peak = frame_peak
                else:
                    agc_peak = max(0.002, agc_peak * 0.992)

                norm_samples = samples / agc_peak

                # Compute FFT magnitude and convert to Web-Audio-style Decibels (-68 dB to -10 dB)
                spectrum = np.abs(np.fft.rfft(norm_samples * window)) / (CHUNK * 0.5)
                db_spectrum = 20.0 * np.log10(np.maximum(spectrum, 1e-7))

                min_db = -68.0
                max_db = -10.0
                norm_db = np.clip((db_spectrum - min_db) / (max_db - min_db), 0.0, 1.0)

                raw_bins = np.zeros(NUM_BINS, dtype=np.float32)
                for i, sl in enumerate(bin_slices):
                    # Gentle perceptual treble boost (+0% bass -> +35% highs)
                    tilt = 1.0 + (i / NUM_BINS) * 0.35
                    val = float(np.max(norm_db[sl])) * tilt * 255.0
                    raw_bins[i] = min(255.0, val)

                # Fast attack, smooth decay
                smoothed = np.where(raw_bins > smoothed, raw_bins * 0.8 + smoothed * 0.2, smoothed * 0.65 + raw_bins * 0.35)
                with state._lock:
                    state.fft_bins = [int(v) for v in smoothed]

        except Exception as e:
            with state._lock:
                state.audio_status = f"Audio standby ({e})"
                state.fft_bins = []
        finally:
            try:
                if stream:
                    stream.stop_stream()
                    stream.close()
                if p:
                    p.terminate()
            except Exception:
                pass

        audio_reconnect_event.wait(3.0)


# ---------------------------------------------------------
# HTTP Server & API
# ---------------------------------------------------------
class OverlayHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def translate_path(self, path: str) -> str:
        clean = path.split("?", 1)[0].split("#", 1)[0].lstrip("/")
        if not clean:
            return os.path.join(BUNDLE_DIR, "host.html")
        if clean == "settings":
            return os.path.join(BUNDLE_DIR, "settings.html")
        if clean == "creator":
            return os.path.join(BUNDLE_DIR, "creator.html")
        if clean.startswith("skins/"):
            rel = clean[len("skins/"):].replace("/", os.sep)
            return os.path.join(SKINS_DIR, rel)
        return os.path.join(BUNDLE_DIR, clean)

    def _send_json(self, payload: dict, status: int = 200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        route = self.path.split("?", 1)[0]
        if route == "/api/state":
            with state._lock:
                track_payload = dict(state.track)
                if track_payload.get("isPlaying") and track_payload.get("source") == "smtc" and _smtc_anchor["anchor_mono"] > 0:
                    live_ms = _smtc_anchor["anchor_pos_ms"] + int((time.monotonic() - _smtc_anchor["anchor_mono"]) * 1000)
                    dur_ms = track_payload.get("durationMs", 0)
                    track_payload["progressMs"] = min(dur_ms, max(0, live_ms)) if dur_ms > 0 else max(0, live_ms)
                track_payload["eqStatus"] = "WASAPI" if state.fft_bins else ""
                self._send_json({
                    "active_skin": state.config.get("active_skin"),
                    "track": track_payload,
                    "bins": state.fft_bins,
                })
            return

        if route == "/api/skin-source":
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            skin_id = "".join(c for c in (qs.get("id", [""])[0]) if c.isalnum() or c in ("-", "_"))
            folder = os.path.join(SKINS_DIR, skin_id)
            if not skin_id or not os.path.isdir(folder):
                self._send_json({"ok": False, "error": "Skin not found"}, status=404)
                return

            def read_opt(fname):
                fpath = os.path.join(folder, fname)
                if os.path.exists(fpath):
                    with open(fpath, "r", encoding="utf-8") as f:
                        return f.read()
                return ""

            self._send_json({
                "ok": True,
                "id": skin_id,
                "manifest": read_opt("skin.json"),
                "html": read_opt("index.html"),
                "css": read_opt("style.css"),
            })
            return

        if route == "/api/config":
            with state._lock:
                self._send_json({
                    "active_port": ACTIVE_PORT,
                    "skins": state.skins,
                    "config": state.config,
                    "obs_connected": state.obs_connected,
                    "obs_error": state.obs_error,
                    "obs_scenes": state.obs_scenes,
                    "audio_devices": state.audio_devices,
                    "audio_status": state.audio_status,
                })
            return

        super().do_GET()

    def do_POST(self):
        route = self.path.split("?", 1)[0]
        body = self._read_json()

        if route == "/api/config":
            if "port" in body:
                try:
                    new_port = int(body["port"])
                    if 1024 <= new_port <= 65535:
                        with state._lock:
                            state.config["port"] = new_port
                            state._save_config()
                except (TypeError, ValueError):
                    pass
            self._send_json({"ok": True})
            return

        if route == "/api/skin":
            skin_id = str(body.get("skin", ""))
            state.set_active_skin(skin_id)
            if tray_icon_ref:
                tray_icon_ref.update_menu()
            self._send_json({"ok": True})
            return

        if route == "/api/save-skin":
            raw_id = str(body.get("id", "")).strip().lower()
            skin_id = "".join(c for c in raw_id.replace(" ", "-") if c.isalnum() or c in ("-", "_"))
            if not skin_id:
                self._send_json({"ok": False, "error": "Invalid skin ID"}, status=400)
                return

            name = str(body.get("name", skin_id)).strip() or skin_id
            author = str(body.get("author", "Community")).strip() or "Community"
            width = max(100, min(1920, int(body.get("width", 450))))
            height = max(50, min(1080, int(body.get("height", 280))))
            html_code = str(body.get("html", ""))
            css_code = str(body.get("css", ""))
            assets = body.get("assets") or []
            editor_state = body.get("editor_state")
            activate = bool(body.get("activate", True))

            folder = os.path.join(SKINS_DIR, skin_id)
            os.makedirs(folder, exist_ok=True)

            # Write any uploaded image/SVG assets into /skins/<id>/assets/
            if isinstance(assets, list) and assets:
                import base64
                assets_dir = os.path.join(folder, "assets")
                os.makedirs(assets_dir, exist_ok=True)
                for asset in assets:
                    fname = os.path.basename(str(asset.get("filename", "")))
                    data_uri = str(asset.get("dataUrl", ""))
                    if not fname or "," not in data_uri:
                        continue
                    try:
                        _, b64_data = data_uri.split(",", 1)
                        raw_bytes = base64.b64decode(b64_data)
                        with open(os.path.join(assets_dir, fname), "wb") as af:
                            af.write(raw_bytes)
                    except Exception:
                        pass

            manifest = {
                "id": skin_id,
                "name": name,
                "author": author,
                "width": width,
                "height": height,
            }
            if editor_state is not None:
                manifest["_editor_state"] = editor_state

            with open(os.path.join(folder, "skin.json"), "w", encoding="utf-8") as f:
                json.dump(manifest, f, indent=2)
            with open(os.path.join(folder, "index.html"), "w", encoding="utf-8") as f:
                f.write(html_code)
            with open(os.path.join(folder, "style.css"), "w", encoding="utf-8") as f:
                f.write(css_code)

            state.discover_skins()
            if activate:
                state.set_active_skin(skin_id)
            if tray_icon_ref:
                tray_icon_ref.menu = build_tray_menu()
                tray_icon_ref.update_menu()

            self._send_json({"ok": True, "id": skin_id})
            return

        if route == "/api/reload-skins":
            state.discover_skins()
            if tray_icon_ref:
                tray_icon_ref.menu = build_tray_menu()
                tray_icon_ref.update_menu()
            self._send_json({"ok": True})
            return

        if route == "/api/obs-config":
            with state._lock:
                obs_cfg = state.config.setdefault("obs", {})
                obs_cfg["host"] = str(body.get("host", "127.0.0.1"))
                obs_cfg["port"] = int(body.get("port", 4455))
                obs_cfg["password"] = str(body.get("password", ""))
                state._save_config()
            obs_reconnect_event.set()
            self._send_json({"ok": True})
            return

        if route == "/api/audio-device":
            device_name = str(body.get("device", "")).strip()
            with state._lock:
                state.config["audio_device"] = device_name
                state._save_config()
            audio_reconnect_event.set()
            self._send_json({"ok": True})
            return

        if route == "/api/scene-map":
            scene = str(body.get("scene", ""))
            skin = str(body.get("skin", ""))
            with state._lock:
                scene_map = state.config.setdefault("obs", {}).setdefault("scene_map", {})
                if skin:
                    scene_map[scene] = skin
                else:
                    scene_map.pop(scene, None)
                state._save_config()
            self._send_json({"ok": True})
            return

        self.send_error(404)


# ---------------------------------------------------------
# System Tray
# ---------------------------------------------------------
def create_tray_icon() -> Image.Image:
    ico_path = os.path.join(BUNDLE_DIR, "app.ico")
    if os.path.exists(ico_path):
        try:
            return Image.open(ico_path).convert("RGBA")
        except Exception:
            pass
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((2, 2, 62, 62), fill=(12, 42, 110, 255), outline=(130, 195, 255, 255), width=3)
    draw.ellipse((8, 8, 56, 56), fill=(24, 115, 245, 255))
    for x0, y0, x1, y1 in [(18, 34, 23, 46), (26, 22, 31, 46), (34, 28, 39, 46), (42, 18, 47, 46)]:
        draw.rectangle((x0, y0, x1, y1), fill=(125, 249, 255, 255))
    return img


def build_tray_menu() -> pystray.Menu:
    def make_skin_handler(sid):
        def _on_click(icon, item):
            state.set_active_skin(sid)
            icon.update_menu()
        return _on_click

    def make_skin_checker(sid):
        def _is_checked(item):
            with state._lock:
                return state.config.get("active_skin") == sid
        return _is_checked

    skin_items = []
    with state._lock:
        current_skins = list(state.skins)

    for s in current_skins:
        skin_items.append(
            pystray.MenuItem(
                s["name"],
                make_skin_handler(s["id"]),
                checked=make_skin_checker(s["id"]),
                radio=True,
            )
        )

    if not skin_items:
        skin_items.append(pystray.MenuItem("No skins found in /skins", None, enabled=False))

    def reload_skins_action(icon, item):
        state.discover_skins()
        icon.menu = build_tray_menu()
        icon.update_menu()

    def open_settings(icon, item):
        webbrowser.open(f"http://{HOST}:{ACTIVE_PORT}/settings")

    def open_creator(icon, item):
        webbrowser.open(f"http://{HOST}:{ACTIVE_PORT}/creator")

    def open_skins_folder(icon, item):
        os.startfile(SKINS_DIR)

    def quit_app(icon, item):
        icon.stop()
        os._exit(0)

    return pystray.Menu(
        pystray.MenuItem("Settings & Scene Rules...", open_settings, default=True),
        pystray.MenuItem("Skin Creator Studio...", open_creator),
        pystray.MenuItem("Active Skin", pystray.Menu(*skin_items)),
        pystray.MenuItem("Reload Skins Folder", reload_skins_action),
        pystray.MenuItem("Open /skins Folder", open_skins_folder),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Exit", quit_app),
    )


ACTIVE_PORT = PORT


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def resolve_configured_port() -> int:
    # 1. Optional CLI flag: EcksNowPlaying.exe --port 9001
    for i, arg in enumerate(sys.argv):
        if arg == "--port" and i + 1 < len(sys.argv):
            try:
                p = int(sys.argv[i + 1])
                if 1024 <= p <= 65535:
                    return p
            except ValueError:
                pass
    # 2. Saved config.json port (defaults to 8765)
    try:
        p = int(state.config.get("port", PORT))
        if 1024 <= p <= 65535:
            return p
    except (TypeError, ValueError):
        pass
    return PORT


def main():
    global ACTIVE_PORT
    threading.Thread(target=metadata_worker, daemon=True).start()
    threading.Thread(target=obs_worker, daemon=True).start()
    threading.Thread(target=audio_worker, daemon=True).start()

    desired_port = resolve_configured_port()
    server = None
    for candidate in [desired_port] + list(range(desired_port + 1, desired_port + 25)):
        try:
            server = ReusableThreadingHTTPServer((HOST, candidate), OverlayHandler)
            ACTIVE_PORT = candidate
            break
        except OSError:
            continue

    if server is None:
        print(f"[ERROR] Could not bind any port starting at {desired_port}.")
        sys.exit(1)

    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"EcksNowPlaying running at http://{HOST}:{ACTIVE_PORT}/ (Creator: http://{HOST}:{ACTIVE_PORT}/creator)")

    # Auto-open Settings on very first launch so new users immediately see the setup screen
    first_run = not os.path.exists(CONFIG_PATH)
    if first_run:
        state._save_config()
        webbrowser.open(f"http://{HOST}:{ACTIVE_PORT}/settings")

    global tray_icon_ref
    tray_icon_ref = pystray.Icon(
        name="EcksNowPlaying",
        icon=create_tray_icon(),
        title="EcksNowPlaying",
        menu=build_tray_menu(),
    )
    tray_icon_ref.run()


if __name__ == "__main__":
    main()