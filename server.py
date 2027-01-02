import asyncio
import atexit
import io
import json
import os
import pathlib
import random
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse

import qrcode
import tornado.httpserver
import tornado.ioloop
import tornado.web
import tornado.websocket

BASE_DIR = pathlib.Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
MEDIA_DIR = BASE_DIR / "media"
SHOW_ASSETS_DIR = BASE_DIR / "show_assets"
QUIZ_MEDIA_DIR = BASE_DIR / "quiz_media"
SHOW_VIDEO_DIR = BASE_DIR / "show_video"
CONFIG_PATH = BASE_DIR / "config.json"
WISHES_PATH = BASE_DIR / "wishes.json"


DEFAULT_WISHES = [
    {"id": "seed_1", "name": "Ban Tổ Chức YEP", "attend": "yes", "text": "Hẹn gặp đại gia đình FATP-PE-EMD đúng 09:00 sáng 03/01/2027 tại Hương Quê!", "ts": 1},
    {"id": "seed_2", "name": "Team FATP-PE-EMD", "attend": "yes", "text": "Chúc toàn thể anh chị em năm 2027 thật nhiều sức khỏe, bứt phá và trúng Giải Đặc Biệt!", "ts": 2},
]


def load_wishes() -> list[dict]:
    if WISHES_PATH.exists():
        try:
            with open(WISHES_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list) and data:
                return data[-200:]
        except Exception:
            pass
    return [dict(item) for item in DEFAULT_WISHES]


def save_wishes(wishes: list[dict]) -> None:
    try:
        tmp = WISHES_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(wishes[-200:], f, ensure_ascii=False, indent=2)
        os.replace(tmp, WISHES_PATH)
    except Exception:
        pass


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


class GameState:
    def __init__(self, port: int):
        self.port = port
        self.local_ip = get_local_ip()
        self.public_url = ""
        self.is_cloud = bool(os.environ.get("RENDER") or os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("PORT"))
        if self.is_cloud:
            self.tunnel_status = "cloud"
        elif (BASE_DIR / "cloudflared.exe").exists() and sys.platform.startswith("win"):
            self.tunnel_status = "connecting"
        else:
            self.tunnel_status = "lan_only"
        self.race_status = "waiting"  # waiting | countdown | running | locked | finished
        self.round_id = 1
        self.heart_count = 0
        self.wishes: list[dict] = load_wishes()
        self.players: dict[str, dict] = {}
        self.total_taps = 0
        self.scene_index = 0
        self.speaker_index = 0
        self.word_index = 0
        self.word_revealed = False
        self.word_hint_shown = False
        self.song_index = 0
        self.song_revealed = False
        self.song_hint_shown = False
        self.quiz_index = 0
        self.quiz_options_shown = False
        self.quiz_revealed = False
        self.quiz_hint_shown = False
        self.bots_active = False
        self.command_seq = 0
        self.last_command = None
        self.ws_clients: set[tornado.websocket.WebSocketHandler] = set()
        self.fortune_pool: list[int] = []
        self.drawn_fortunes: dict[str, int] = {}
        self._reset_fortune_deck()

    def _reset_fortune_deck(self):
        total = len(load_config().get("fortunes", []))
        self.fortune_pool = list(range(total))
        random.shuffle(self.fortune_pool)
        self.drawn_fortunes.clear()

    def draw_unique_fortune(self, pid: str, slot: int = 0) -> dict:
        fortunes = load_config().get("fortunes", [])
        if not fortunes:
            return {"index": 0, "fortune": None}
        if pid and pid in self.drawn_fortunes:
            idx = self.drawn_fortunes[pid] % len(fortunes)
            return {"index": idx, "fortune": fortunes[idx]}
        if not self.fortune_pool:
            self.fortune_pool = list(range(len(fortunes)))
            random.shuffle(self.fortune_pool)
        # Prefer an unused fortune matching the wheel's landing category (idx % 8 == slot % 8)
        match_pos = next((i for i, v in enumerate(self.fortune_pool) if v % 8 == slot % 8), None)
        idx = self.fortune_pool.pop(match_pos) if match_pos is not None else self.fortune_pool.pop()
        if pid:
            self.drawn_fortunes[pid] = idx
        return {"index": idx, "fortune": fortunes[idx]}

    def play_url(self, request_host: str = "", request_proto: str = "http") -> str:
        if self.public_url.strip():
            base = self.public_url.strip().rstrip("/")
            return f"{base}/play"
        if self.is_cloud and request_host:
            return f"{request_proto}://{request_host}/play"
        return f"http://{self.local_ip}:{self.port}/play"

    def snapshot(self, request_host: str = "", request_proto: str = "http") -> dict:
        ranked = sorted(
            self.players.values(),
            key=lambda p: (-p["taps"], p["joined_at"]),
        )
        top_n = load_config().get("race", {}).get("topCount", 5)
        return {
            "race_status": self.race_status,
            "round_id": self.round_id,
            "heart_count": self.heart_count,
            "player_count": len(self.players),
            "total_taps": self.total_taps,
            "leaderboard": [
                {"id": p["id"], "name": p["name"], "taps": p["taps"]}
                for p in ranked[: max(top_n, 30)]
            ],
            "play_url": self.play_url(request_host, request_proto),
            "public_url": self.public_url,
            "tunnel_status": self.tunnel_status,
            "local_ip": self.local_ip,
            "port": self.port,
            "scene_index": self.scene_index,
            "speaker_index": self.speaker_index,
            "word_index": self.word_index,
            "word_revealed": self.word_revealed,
            "word_hint_shown": self.word_hint_shown,
            "song_index": self.song_index,
            "song_revealed": self.song_revealed,
            "song_hint_shown": self.song_hint_shown,
            "quiz_index": self.quiz_index,
            "quiz_options_shown": self.quiz_options_shown,
            "quiz_revealed": self.quiz_revealed,
            "quiz_hint_shown": self.quiz_hint_shown,
            "bots_active": self.bots_active,
            "command_seq": self.command_seq,
            "last_command": self.last_command,
        }

    def broadcast_nowait(self):
        if not self.ws_clients:
            return
        payload = json.dumps({"type": "state", "data": self.snapshot()}, ensure_ascii=False)
        dead = []
        for c in list(self.ws_clients):
            try:
                c.write_message(payload)
            except Exception:
                dead.append(c)
        for d in dead:
            self.ws_clients.discard(d)


STATE: GameState | None = None


class PageHandler(tornado.web.RequestHandler):
    def initialize(self, filename: str):
        self.filename = filename

    def get(self):
        path = STATIC_DIR / self.filename
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.write(path.read_text(encoding="utf-8"))


class ConfigHandler(tornado.web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.write(json.dumps(load_config(), ensure_ascii=False))


class StateHandler(tornado.web.RequestHandler):
    def get(self):
        pid = self.get_argument("pid", "").strip()
        proto = self.request.headers.get("X-Forwarded-Proto", self.request.protocol)
        snap = STATE.snapshot(self.request.host, proto)
        if pid and pid in STATE.players:
            ranked = sorted(STATE.players.values(), key=lambda p: (-p["taps"], p["joined_at"]))
            rank = next((i + 1 for i, p in enumerate(ranked) if p["id"] == pid), None)
            snap["me"] = {
                "id": pid,
                "name": STATE.players[pid]["name"],
                "taps": STATE.players[pid]["taps"],
                "rank": rank,
            }
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.write(json.dumps(snap, ensure_ascii=False))


class QrHandler(tornado.web.RequestHandler):
    def get(self):
        proto = self.request.headers.get("X-Forwarded-Proto", self.request.protocol)
        url = self.get_argument("url", "").strip() or STATE.play_url(self.request.host, proto)
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=2,
        )
        qr.add_data(url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#7F1D1D", back_color="#FFFBEB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        self.set_header("Content-Type", "image/png")
        self.set_header("Cache-Control", "no-store")
        self.write(buf.getvalue())


class JoinHandler(tornado.web.RequestHandler):
    def post(self):
        data = json.loads(self.request.body or "{}")
        pid = str(data.get("id", "")).strip()[:40]
        name = str(data.get("name", "")).strip()[:32]
        if not pid or not name:
            self.set_status(400)
            self.write({"ok": False, "error": "Vui lòng nhập tên của bạn!"})
            return
        if pid not in STATE.players:
            STATE.players[pid] = {
                "id": pid,
                "name": name,
                "taps": 0,
                "joined_at": time.time(),
                "is_bot": False,
            }
        else:
            STATE.players[pid]["name"] = name
        STATE.broadcast_nowait()
        self.write({"ok": True, "player": STATE.players[pid], "race_status": STATE.race_status})


class TapHandler(tornado.web.RequestHandler):
    def post(self):
        data = json.loads(self.request.body or "{}")
        pid = str(data.get("id", "")).strip()
        add = int(data.get("add", 0))
        if pid not in STATE.players:
            self.set_status(404)
            self.write({"ok": False, "error": "not_joined"})
            return
        if STATE.race_status != "running":
            self.write({"ok": True, "accepted": 0, "taps": STATE.players[pid]["taps"], "race_status": STATE.race_status})
            return
        # Cap batch safely to prevent auto-clicker abuse (~25 taps / 0.5s)
        accepted = max(0, min(add, 25))
        STATE.players[pid]["taps"] += accepted
        STATE.total_taps += accepted
        STATE.broadcast_nowait()
        self.write({"ok": True, "accepted": accepted, "taps": STATE.players[pid]["taps"], "race_status": STATE.race_status})


def bot_worker():
    sample_names = [
        "Minh Anh", "Tuấn Kiệt", "Hương Giang", "Đức Thắng", "Thảo Vy",
        "Quốc Bảo", "Ngọc Lan", "Hoàng Nam", "Phương Linh", "Gia Huy",
        "Thanh Trúc", "Anh Khoa", "Bảo Ngọc", "Văn Hùng", "Khánh Linh",
        "Minh Quân", "Thu Hà", "Trọng Nghĩa", "Yến Nhi", "Hải Đăng",
        "Thùy Dương", "Quang Vinh", "Ngọc Ánh", "Mạnh Cường", "Kim Ngân",
        "Xuân Trường", "Mai Phương", "Đình Phong", "Lan Anh", "Nhật Minh",
        "Bảo Trâm", "Thành Đạt", "Hồng Nhung", "Trung Kiên", "Diệu Linh",
    ]
    # Ensure 70 bot players exist
    for i in range(1, 71):
        pid = f"bot_{i:02d}"
        if pid not in STATE.players:
            base = sample_names[(i - 1) % len(sample_names)]
            dept = ["PE", "FATP", "EMD", "QA", "TE"][i % 5]
            STATE.players[pid] = {
                "id": pid,
                "name": f"{base} · {dept}",
                "taps": 0,
                "joined_at": time.time() + i * 0.001,
                "is_bot": True,
                "speed": random.uniform(2.5, 6.2),
            }
    STATE.broadcast_nowait()

    while STATE.bots_active:
        if STATE.race_status == "running":
            added = 0
            for p in STATE.players.values():
                if p.get("is_bot"):
                    inc = max(1, int(random.gauss(p["speed"], 1.3)))
                    p["taps"] += inc
                    added += inc
            STATE.total_taps += added
            STATE.broadcast_nowait()
        elif STATE.race_status in ("locked", "finished"):
            break
        time.sleep(0.45)
    STATE.bots_active = False
    STATE.broadcast_nowait()


class HeartHandler(tornado.web.RequestHandler):
    def post(self):
        STATE.heart_count += 1
        self.write({"ok": True, "heart_count": STATE.heart_count})


class WishesHandler(tornado.web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.write(json.dumps({"ok": True, "wishes": list(reversed(STATE.wishes[-200:]))}, ensure_ascii=False))

    def post(self):
        data = json.loads(self.request.body or "{}")
        name = str(data.get("name", "")).strip()[:40]
        text = str(data.get("text", "")).strip()[:160]
        attend = "remote" if data.get("attend") == "remote" else "yes"
        if not name or not text:
            self.set_status(400)
            self.write({"ok": False, "error": "missing_fields"})
            return
        entry = {
            "id": f"w_{int(time.time() * 1000)}_{random.randint(100, 999)}",
            "name": name,
            "attend": attend,
            "text": text,
            "ts": int(time.time()),
        }
        STATE.wishes.append(entry)
        if len(STATE.wishes) > 200:
            STATE.wishes = STATE.wishes[-200:]
        save_wishes(STATE.wishes)
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.write(json.dumps({"ok": True, "wish": entry, "wishes": list(reversed(STATE.wishes[-200:]))}, ensure_ascii=False))


class RaceActionHandler(tornado.web.RequestHandler):
    def initialize(self, action: str):
        self.action = action

    def post(self):
        data = json.loads(self.request.body or "{}")
        if self.action == "status":
            status = data.get("status", "waiting")
            if status in ("waiting", "countdown", "running", "locked", "finished"):
                STATE.race_status = status
        elif self.action == "reset":
            STATE.race_status = "waiting"
            STATE.round_id += 1
            STATE.bots_active = False
            STATE.total_taps = 0
            STATE._reset_fortune_deck()
            if data.get("clear_players", False):
                STATE.players.clear()
            else:
                for p in STATE.players.values():
                    p["taps"] = 0
        elif self.action == "bots":
            if not STATE.bots_active:
                STATE.bots_active = True
                threading.Thread(target=bot_worker, daemon=True).start()
            else:
                STATE.bots_active = False
        elif self.action == "clear_bots":
            STATE.bots_active = False
            STATE.players = {k: v for k, v in STATE.players.items() if not v.get("is_bot")}
            STATE.total_taps = sum(p["taps"] for p in STATE.players.values())
        STATE.broadcast_nowait()
        self.write({"ok": True, "state": STATE.snapshot()})


class RemoteCommandHandler(tornado.web.RequestHandler):
    def post(self):
        data = json.loads(self.request.body or "{}")
        cmd = data.get("cmd", "")
        if "scene_index" in data:
            STATE.scene_index = int(data["scene_index"])
        if "speaker_index" in data:
            STATE.speaker_index = int(data["speaker_index"])
        if "word_index" in data:
            STATE.word_index = int(data["word_index"])
            STATE.word_revealed = False
            STATE.word_hint_shown = False
        if "word_revealed" in data:
            STATE.word_revealed = bool(data["word_revealed"])
        if "word_hint_shown" in data:
            STATE.word_hint_shown = bool(data["word_hint_shown"])
        if "song_index" in data:
            STATE.song_index = int(data["song_index"])
            STATE.song_revealed = False
            STATE.song_hint_shown = False
        if "song_revealed" in data:
            STATE.song_revealed = bool(data["song_revealed"])
        if "song_hint_shown" in data:
            STATE.song_hint_shown = bool(data["song_hint_shown"])
        if "quiz_index" in data:
            STATE.quiz_index = int(data["quiz_index"])
            STATE.quiz_options_shown = bool(data.get("quiz_options_shown", False))
            STATE.quiz_revealed = bool(data.get("quiz_revealed", False))
            STATE.quiz_hint_shown = bool(data.get("quiz_hint_shown", False))
        if "quiz_options_shown" in data:
            STATE.quiz_options_shown = bool(data["quiz_options_shown"])
        if "quiz_revealed" in data:
            STATE.quiz_revealed = bool(data["quiz_revealed"])
        if "quiz_hint_shown" in data:
            STATE.quiz_hint_shown = bool(data["quiz_hint_shown"])
        if "public_url" in data:
            STATE.public_url = str(data["public_url"]).strip()
        if cmd:
            STATE.command_seq += 1
            STATE.last_command = {"cmd": cmd, "payload": data.get("payload"), "seq": STATE.command_seq}
        STATE.broadcast_nowait()
        self.write({"ok": True, "state": STATE.snapshot()})


class StageWebSocket(tornado.websocket.WebSocketHandler):
    def check_origin(self, origin):
        return True

    def open(self):
        STATE.ws_clients.add(self)
        self.write_message(json.dumps({"type": "state", "data": STATE.snapshot()}, ensure_ascii=False))

    def on_close(self):
        STATE.ws_clients.discard(self)


class FaviconHandler(tornado.web.RequestHandler):
    def get(self):
        self.set_status(204)


class DirListHandler(tornado.web.RequestHandler):
    def initialize(self, directory: pathlib.Path):
        self.directory = directory

    def get(self):
        files = sorted(f.name for f in self.directory.iterdir() if f.is_file()) if self.directory.is_dir() else []
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.write(json.dumps({"files": files}, ensure_ascii=False))


class BgInfoHandler(tornado.web.RequestHandler):
    def get(self):
        has_mp4 = (SHOW_ASSETS_DIR / "quiz_bg.mp4").is_file()
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.write(json.dumps({"video": "/assets/quiz_bg.mp4" if has_mp4 else None, "image": "/assets/quiz_bg.jpg"}))


class CachedStaticHandler(tornado.web.StaticFileHandler):
    def set_extra_headers(self, path):
        self.set_header("Cache-Control", "public, max-age=86400")


class FortuneDrawHandler(tornado.web.RequestHandler):
    def post(self):
        data = json.loads(self.request.body or "{}")
        pid = str(data.get("pid", "")).strip()[:40]
        slot = int(data.get("slot", 0))
        res = STATE.draw_unique_fortune(pid, slot)
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.write(json.dumps({"ok": True, **res}, ensure_ascii=False))


def make_app():
    return tornado.web.Application([
        (r"/favicon.ico", FaviconHandler),
        (r"/", PageHandler, {"filename": "show.html"}),
        (r"/show", PageHandler, {"filename": "show.html"}),
        (r"/race", PageHandler, {"filename": "stage.html"}),
        (r"/quiz", PageHandler, {"filename": "quiz.html"}),
        (r"/game3", PageHandler, {"filename": "game3.html"}),
        (r"/play", PageHandler, {"filename": "play.html"}),
        (r"/remote", PageHandler, {"filename": "remote.html"}),
        (r"/thiepmoi", PageHandler, {"filename": "invite.html"}),
        (r"/thiep", PageHandler, {"filename": "invite.html"}),
        (r"/invite", PageHandler, {"filename": "invite.html"}),
        (r"/api/config", ConfigHandler),
        (r"/api/state", StateHandler),
        (r"/api/qr.png", QrHandler),
        (r"/api/join", JoinHandler),
        (r"/api/tap", TapHandler),
        (r"/api/heart", HeartHandler),
        (r"/api/wishes", WishesHandler),
        (r"/api/fortune/draw", FortuneDrawHandler),
        (r"/api/video_list", DirListHandler, {"directory": SHOW_VIDEO_DIR}),
        (r"/api/quiz_media", DirListHandler, {"directory": QUIZ_MEDIA_DIR}),
        (r"/api/bg_info", BgInfoHandler),
        (r"/api/race/status", RaceActionHandler, {"action": "status"}),
        (r"/api/race/reset", RaceActionHandler, {"action": "reset"}),
        (r"/api/race/bots", RaceActionHandler, {"action": "bots"}),
        (r"/api/race/clear_bots", RaceActionHandler, {"action": "clear_bots"}),
        (r"/api/remote/command", RemoteCommandHandler),
        (r"/ws/stage", StageWebSocket),
        (r"/assets/(.*)", CachedStaticHandler, {"path": str(SHOW_ASSETS_DIR)}),
        (r"/quiz_media/(.*)", CachedStaticHandler, {"path": str(QUIZ_MEDIA_DIR)}),
        (r"/video/(.*)", CachedStaticHandler, {"path": str(SHOW_VIDEO_DIR)}),
        (r"/media/(.*)", tornado.web.StaticFileHandler, {"path": str(MEDIA_DIR)}),
    ])


_CF_PROC = None


def start_cloudflare_tunnel(port: int):
    global _CF_PROC
    cf_exe = BASE_DIR / "cloudflared.exe"
    if not cf_exe.exists():
        STATE.tunnel_status = "lan_only"
        return
    try:
        _CF_PROC = subprocess.Popen(
            [str(cf_exe), "tunnel", "--protocol", "http2", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        atexit.register(lambda: _CF_PROC.terminate() if _CF_PROC and _CF_PROC.poll() is None else None)
        url_re = re.compile(r"https://([a-zA-Z0-9-]+)\.trycloudflare\.com")
        pending_pub = ""
        pending_host = ""
        got_url = False
        for line in _CF_PROC.stdout:
            m = url_re.search(line)
            if m:
                sub = m.group(1).lower()
                if sub not in ("api", "www", "update"):
                    pending_pub = m.group(0)
                    pending_host = f"{sub}.trycloudflare.com"
            if pending_pub and not got_url and "Registered tunnel connection" in line:
                # Wait until DNS actually resolves before showing the QR code
                for _ in range(20):
                    try:
                        socket.getaddrinfo(pending_host, 443)
                        break
                    except socket.gaierror:
                        time.sleep(0.5)
                time.sleep(1.5)
                STATE.public_url = pending_pub
                STATE.tunnel_status = "ready"
                got_url = True
                print(f"  [4G READY] Link quet QR cho 70 dien thoai: {STATE.play_url()}")
                STATE.broadcast_nowait()
        if not got_url:
            STATE.tunnel_status = "lan_only"
            STATE.broadcast_nowait()
    except Exception as exc:
        print("Cloudflare tunnel error:", exc)
        STATE.tunnel_status = "lan_only"
        STATE.broadcast_nowait()


def main():
    global STATE
    port = int(os.environ.get("PORT") or os.environ.get("YEP_PORT") or "8765")
    STATE = GameState(port=port)
    app = make_app()
    server = tornado.httpserver.HTTPServer(app)
    server.listen(port)
    if not STATE.is_cloud and os.environ.get("YEP_NO_TUNNEL", "") != "1" and sys.platform.startswith("win"):
        threading.Thread(target=start_cloudflare_tunnel, args=(port,), daemon=True).start()
    print(f"======================================================")
    print(f"  YEP 2027 · FATP-PE-EMD STAGE APP DANG CHAY!")
    print(f"  - Man hinh san khau : http://localhost:{port}/")
    print(f"  - Remote cho MC     : http://{STATE.local_ip}:{port}/remote")
    print(f"  - Nguoi choi (LAN)  : http://{STATE.local_ip}:{port}/play")
    print(f"======================================================")
    tornado.ioloop.IOLoop.current().start()


if __name__ == "__main__":
    main()
