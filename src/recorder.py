"""位置入力ツールの HTTP サーバー。記録の保存は SqliteStore（store.py）、値の検査・書込み値の組み立ては record_ops.py。

  python src/recorder.py [--db data/stats.sqlite3] [--port 8765] [--no-browser]

行の指定は、DB の id（stats.id）で行う（旧 Excel の行番号ではない）。
画面に返す行は record_ops.record_view / recent_view / candidate_view の形（キーは id）。

要求元の検査（request_problem）: 待ち受けは 127.0.0.1 のみだが、利用者のブラウザで開いた別のページからは届くため、
Host がこのサーバーの名前でない要求（DNS リバインディング）、Origin が異なる POST、Content-Type が
application/json でない POST（プリフライトなしで送れる形式）を拒否する。同じ PC の別プログラムは防げない。
"""
import json, os, threading, re, sys, csv, webbrowser
from pathlib import Path
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import court_geom as G
import fields as FD
import match_ops as MO
import record_ops as RO
import schema as S
from store import SqliteStore
try:
    import court_calib as C
except Exception as _e:  # numpy / Pillow が無い場合は画像モード以外で動作
    C = None
    C_ERR = str(_e)

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
DATA = ROOT / "data"          # DB・ログ・設定・バックアップ（Git管理外）


def _config(name):
    """config/ を優先し、無ければこのファイルと同じフォルダを探す（平らに置いても動く）。どちらにも無ければ config/ を返す。"""
    for d in (ROOT / "config", BASE):
        if (d / name).exists():
            return d / name
    return (ROOT / "config" if (ROOT / "config").is_dir() else BASE) / name


HTML = BASE / "recorder.html"
DB_PATH = DATA / "stats.sqlite3"
BACKUP_DIR = DATA / "backup"
KEEP_BACKUPS = 10
PORT = 8765
RECENT_N = 6                  # 画面に出す直近の記録の件数
LOG_CSV = DATA / "position_log.csv"
PROFILES = _config("venue_profiles.json")
POS_KINDS = tuple(g.key for g in S.POSITION_GROUPS)      # start / touch / land

LOCAL_HOSTS = ("127.0.0.1", "localhost")
MAX_DRAIN = 32 * 1024 * 1024  # 拒否した要求の本文を読み捨てる上限

LOCK = threading.Lock()       # 「読む → 検査 → 書く」を1リクエストずつ直列にする
STORE = None                  # SqliteStore（起動時に開く）
CREATED_IDS = set()           # この起動中に START で作成した行の id（初回編集のバックアップ判定、取消の可否）
SETTINGS = G.load_settings(DATA)
EDIT_BACKED_UP = False


def db():
    if STORE is None:
        raise ValueError("DB が開かれていません。")
    return STORE


# ---------- 読み取り ----------
def read_state():
    s = db()
    return {"file": Path(s.path).name, "row_count": s.query("SELECT COUNT(*) AS n FROM stats")[0]["n"],
            "last_id": s.last_id(), "recent": [RO.recent_view(r) for r in s.recent(RECENT_N)],
            "matches": [m["match_id"] for m in s.list_matches()], "match_info": match_infos(),
            "matrix_version": FD.MATRIX["version"], "settings": SETTINGS, "calib_ready": C is not None, "calib_error": None if C else C_ERR}


def match_infos():
    """登録済みの試合の一覧（日付順）。記録の行数と、対象選手のロスター情報（登録があれば）を付ける。"""
    s = db()
    rows = {r["match_id"]: r["n"] for r in s.query("SELECT match_id, COUNT(*) AS n FROM stats GROUP BY match_id")}
    out = []
    for m in s.list_matches():
        subj = s.subject(m["match_id"]) or {}
        out.append({**m, "rows": rows.get(m["match_id"], 0), "subject_position": subj.get("position"),
                    "subject_name": subj.get("family_name")})
    return out


def find_rows(match_id, rally):
    rows = db().find({"match_id": match_id, "rally_seq": RO.to_int(rally, "rally_seq", 1)})
    return [RO.candidate_view(r) for r in rows]


def get_row(row_id):
    if row_id in (None, ""):
        raise ValueError("id が指定されていません。")
    r = db().get(RO.to_int(row_id, "id", 1))
    if r is None:
        raise ValueError(f"id {row_id} の行がありません。")
    return r


def current_id(d):
    """編集中レコードの id（画面の current_id）。"""
    if d.get("current_id") in (None, "", 0, "0"):
        raise ValueError("編集中レコードがありません。")
    return RO.to_int(d["current_id"], "current_id", 1)


# ---------- バックアップ ----------
def backup_now():
    return db().backup(BACKUP_DIR, KEEP_BACKUPS)


def backup_once_for_edit():
    """この起動中に作成していない行を初めて編集するときだけ、事前に DB を複製する。"""
    global EDIT_BACKED_UP
    if not EDIT_BACKED_UP:
        backup_now()
        EDIT_BACKED_UP = True


# ---------- 位置ログ ----------
def init_log():
    LOG_CSV.parent.mkdir(parents=True, exist_ok=True)
    if LOG_CSV.exists():
        with open(LOG_CSV, encoding="utf-8-sig") as f:
            first = f.readline().strip().split(",")
        if first != RO.LOG_COLS:      # 列が変わった旧ログは退避して、新しいログを作る
            LOG_CSV.rename(LOG_CSV.with_name(f"position_log_old_{datetime.now():%Y%m%d_%H%M%S}.csv"))


def log_position(op, row, kind, x, y, cl, pix):
    """位置ログに1行追記する。記録（DB）は保存済みのため、書けなくても例外にせず、警告の文を返す。"""
    try:
        new = not LOG_CSV.exists()
        with open(LOG_CSV, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if new:
                w.writerow(RO.LOG_COLS)
            w.writerow(RO.log_values(op, row, kind, x, y, cl, pix, SETTINGS, datetime.now().isoformat(timespec="seconds")))
        return []
    except OSError as e:
        return [f"位置ログに書き込めませんでした（記録は保存済みです）: {e}"]


def need_calib():
    if C is None:
        raise ValueError("画像モードには numpy と Pillow が必要です: pip install numpy pillow（" + C_ERR + "）")


def load_profiles():
    return json.loads(PROFILES.read_text(encoding="utf-8")) if PROFILES.exists() else {}


# ---------- HTTP ----------
def request_problem(method, headers, port):
    """要求を拒否する場合は (ステータス, 理由)、受け付ける場合は None。"""
    host = (headers.get("Host") or "").strip().lower()
    allowed = {f"{h}:{port}" for h in LOCAL_HOSTS}
    if port == 80:                                   # ブラウザは既定のポート番号を省略する
        allowed |= set(LOCAL_HOSTS)
    if host not in allowed:
        return 403, f"このホスト名では利用できません。http://127.0.0.1:{port}/ を開いてください。"
    if method != "POST":
        return None
    origin = headers.get("Origin")                   # ブラウザ以外のクライアントは付けないことがある
    if origin is not None and origin.strip().lower() != "http://" + host:
        return 403, "別のページからの要求は受け付けません。"
    if (headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
        return 415, "Content-Type は application/json にしてください。"
    return None


class Server(ThreadingHTTPServer):
    # Windows では SO_REUSEADDR により、使用中のポートに二重に bind できてしまい、古いプロセスが応答し続ける。
    # Windows では無効にして、使用中ならエラーにする。
    allow_reuse_address = (os.name != "nt")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def rejected(self, method):
        """要求元の検査で拒否する場合は、エラーを返して True。"""
        problem = request_problem(method, self.headers, self.server.server_address[1])
        if problem is None:
            return False
        if method == "POST":
            self.drain_body()        # 未読の本文を残して閉じると、クライアントが応答を読めないことがある（Windows）
        self.send_json({"ok": False, "error": problem[1]}, problem[0])
        return True

    def drain_body(self):
        try:
            left = min(max(int(self.headers.get("Content-Length", "0")), 0), MAX_DRAIN)
            self.connection.settimeout(5)
            while left:
                chunk = self.rfile.read(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
        except (ValueError, OSError):
            pass

    def do_GET(self):
        if self.rejected("GET"):
            return
        if self.path in ("/", "/index.html"):
            b = HTML.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        try:
            if self.path == "/state":
                with LOCK:
                    self.send_json(read_state())
            elif self.path == "/matrix":
                self.send_json({"ok": True, **FD.MATRIX})
            elif self.path == "/layout":
                self.send_json({"ok": True, "cells": G.layout_cells()})
            elif self.path == "/profiles":
                self.send_json({"ok": True, "profiles": load_profiles(), "points": C.meta() if C else []})
            else:
                self.send_error(404)
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, 500)

    def do_POST(self):
        global SETTINGS
        if self.rejected("POST"):
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n < 0:
                raise ValueError("Content-Length が負です")
            data = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(data, dict):
                raise ValueError("JSON のオブジェクトではありません")
        except ValueError as e:       # 本文が不正（JSON でない、Content-Length が整数でない等）。例外で接続を切らず、400 で返す
            self.send_json({"ok": False, "error": f"リクエストの本文が不正です: {e}"}, 400)
            return
        try:
            p = self.path
            if p == "/classify":
                self.send_json({"ok": True, **G.classify(float(data["x"]), float(data["y"]), SETTINGS)}); return
            if p == "/parse_ts":
                self.send_json({"ok": True, "text": RO.fmt_seconds(RO.parse_seconds(data.get("timestamp")))}); return
            if p == "/autofill":
                at, vals = data.get("action_type"), {}
                for k, v in (data.get("fields") or {}).items():
                    if k in FD.BY_NAME:
                        try:
                            vals[k] = FD.convert(FD.BY_NAME[k], v)
                        except ValueError:
                            pass
                self.send_json({"ok": True, "fields": {k: str(v) for k, v in FD.autofill(at, vals).items()}}); return
            if p == "/settings":
                SETTINGS = G.save_settings(DATA, {**SETTINGS, **data}); self.send_json({"ok": True, "settings": SETTINGS}); return
            if p == "/profile_save":
                name = re.sub(r"[^0-9A-Za-z_\-]", "_", str(data["name"]).strip())
                if not name:
                    raise ValueError("プロファイル名（半角英数）を入力してください。")
                profs = load_profiles()
                profs[name] = {"label": data.get("label") or name, "free_rgb": data["free_rgb"], "free_tol": int(data.get("free_tol", 42)),
                               "center_rgb": data.get("center_rgb"), "center_tol": int(data.get("center_tol", 42)), "line_min": int(data.get("line_min", 235))}
                PROFILES.write_text(json.dumps(profs, ensure_ascii=False, indent=1), encoding="utf-8")
                self.send_json({"ok": True, "profiles": profs}); return
            if p == "/calib_auto":
                need_calib()
                prof = load_profiles().get(data.get("profile"))
                if not prof:
                    raise ValueError("プロファイルが見つかりません。")
                a = C.decode_image(data["image"])
                self.send_json({"ok": True, "img": [a.shape[1], a.shape[0]], **C.auto_calibrate(a, prof)}); return
            if p == "/calib_manual":
                need_calib()
                prof = load_profiles().get(data.get("profile")) or {}
                k = float(prof["lens_k"]) if prof.get("lens_k") is not None else 0.0
                self.send_json({"ok": True, **C.manual_calibrate(data["points"], k, tuple(data.get("center") or (640.0, 360.0)))}); return
            if p == "/profile_lens":
                profs = load_profiles()
                if data.get("profile") not in profs:
                    raise ValueError("プロファイルが見つかりません。")
                profs[data["profile"]]["lens_k"] = round(float(data["k"]), 4)
                PROFILES.write_text(json.dumps(profs, ensure_ascii=False, indent=1), encoding="utf-8")
                self.send_json({"ok": True, "profiles": profs}); return
            if p == "/overlay":
                need_calib()
                lens = data.get("lens") or {"k": 0.0, "cx": 0.0, "cy": 0.0}
                self.send_json({"ok": True, **C.overlay(data["H"], data["side"], bool(data.get("sub", True)), float(lens["k"]), (lens["cx"], lens["cy"]))}); return
            if p == "/pix2court":
                need_calib()
                import numpy as np
                lens = data.get("lens") or {"k": 0.0, "cx": 0.0, "cy": 0.0}
                x, y, sens = C.pix_to_court(np.array(data["H"], float).reshape(3, 3), data["side"], float(data["px"]), float(data["py"]),
                                            float(lens["k"]), (lens["cx"], lens["cy"]))
                self.send_json({"ok": True, "x": x, "y": y, "sens": sens, **G.classify(x, y, SETTINGS)}); return
            routes = {"/confirm": self.confirm, "/update_fields": self.update_fields, "/cancel": self.cancel,
                      "/set_pos": self.set_pos, "/load_row": self.load_row, "/find_rows": self.candidates,
                      "/add_match": self.add_match, "/update_match": self.update_match}
            if p not in routes:
                self.send_error(404); return
            with LOCK:
                out = routes[p](data)
            self.send_json(out)
        except Exception as e:      # StoreError / ValueError は、メッセージをそのまま画面に出す
            self.send_json({"ok": False, "error": str(e)}, 500)

    # --- 記録の操作（いずれも LOCK の中で呼ばれる。行は id で指定する） ---
    def confirm(self, d):
        """START（新規追加）または、編集中レコード（current_id）の位置の上書き。"""
        mode = d.get("position_type")
        if mode not in POS_KINDS:
            raise ValueError("position_type が不正です。")
        warns = []
        if mode == "start":
            plan = RO.plan_start(d, SETTINGS)
            mid = plan.values["match_id"]
            if db().get_match(mid) is None:
                raise ValueError(f"試合 {mid} が登録されていません。先に試合を登録してください。")
            warns = RO.start_warnings(plan.values, db().find({"match_id": mid}))     # 追加前の既存行と比較
            row_id = db().insert(plan.values)
            CREATED_IDS.add(row_id)
        else:
            row_id = current_id(d)
            plan = RO.plan_edit(get_row(row_id), mode, d, SETTINGS)
            if row_id not in CREATED_IDS:
                backup_once_for_edit()
            db().update(row_id, plan.values)
        row = db().get(row_id)
        warns = warns + log_position("confirm", row, mode, plan.x, plan.y, plan.cl, d.get("pix"))
        return {"ok": True, "current": RO.record_view(row), "classified": plan.cl, "warnings": warns}

    def set_pos(self, d):
        """既存行の位置を再設定する。初回のみ事前バックアップ。"""
        mode = d.get("position_type")
        if mode not in POS_KINDS:
            raise ValueError("position_type が不正です。")
        row = get_row(d.get("id"))
        before = RO.view_position(row, mode)
        plan = RO.plan_edit(row, mode, d, SETTINGS)
        backup_once_for_edit()
        db().update(row["id"], plan.values)
        row = db().get(row["id"])
        warns = log_position("set_pos", row, mode, plan.x, plan.y, plan.cl, d.get("pix"))
        return {"ok": True, "current": RO.record_view(row), "before": before, "classified": plan.cl, "warnings": warns}

    def load_row(self, d):
        return {"ok": True, "current": RO.record_view(get_row(d.get("id")))}

    def update_fields(self, d):
        row_id = current_id(d)
        changes = RO.plan_update_fields(get_row(row_id), d)
        if row_id not in CREATED_IDS:
            backup_once_for_edit()
        db().update(row_id, changes)
        return {"ok": True, "current": RO.record_view(db().get(row_id))}

    def cancel(self, d):
        """この起動中に START で作成した、最後の行だけを取り消す。"""
        row_id = RO.to_int(d.get("id"), "id", 1)
        if row_id not in CREATED_IDS:
            raise ValueError("この起動中にSTARTで作成した行以外は削除できません。")
        if row_id != db().last_id():
            raise ValueError("最後に作成した行ではないため削除できません。")
        db().delete(row_id)
        CREATED_IDS.discard(row_id)
        return {"ok": True}

    def add_match(self, d):
        """試合を新規登録する（対象選手の背番号を含む）。"""
        m = MO.parse_new_match(d)
        if db().get_match(m["match_id"]) is not None:
            raise ValueError(f"試合 {m['match_id']} は登録済みです。内容を直す場合は「訂正を保存」を使ってください。")
        db().add_match(**m)
        return {"ok": True, "match_id": m["match_id"], "match_info": match_infos()}

    def update_match(self, d):
        """登録済みの試合の opponent / date / 対象選手の背番号を訂正する（match_id・season・team は変更不可）。"""
        mid = str(d.get("match_id") or "").strip()
        old = db().get_match(mid)
        if old is None:
            raise ValueError(f"試合 {mid or '(未指定)'} は登録されていません。")
        changes = MO.parse_match_changes(d)
        changes = {k: v for k, v in changes.items() if v != old[k]}
        if not changes:
            return {"ok": True, "match_id": mid, "match_info": match_infos(), "warnings": [], "changed": []}
        backup_once_for_edit()
        db().update_match(mid, changes)
        n = next((m["rows"] for m in match_infos() if m["match_id"] == mid), 0)
        warns = []
        if "subject_no" in changes and n:
            warns.append(f"対象選手の背番号を {old['subject_no']} → {changes['subject_no']} に変更しました。"
                         f"この試合の既存 {n} 行の「対象選手」の意味が変わります。")
        return {"ok": True, "match_id": mid, "match_info": match_infos(), "warnings": warns, "changed": list(changes)}

    def candidates(self, d):
        return {"ok": True, "rows": find_rows(d.get("match_id"), d.get("rally_seq"))}


USAGE = """使い方: python src/recorder.py [--db ファイル] [--port 番号] [--no-browser] [-h]

  --db ファイル    記録の DB（既定: data/stats.sqlite3。無ければ新規作成。既存なら起動時に data/backup/ へ複製）
  --port 番号      HTTP のポート（既定: 8765。127.0.0.1 のみで待ち受ける）
  --no-browser     起動時にブラウザを自動で開かない
  -h, --help       この説明を表示して終了する（サーバーは起動しない）
"""


def unknown_args(argv):
    """認識できない引数の一覧を返す（--db・--port は値を1つ取る）。"""
    bad, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a in ("--db", "--port"):
            i += 2
        elif a == "--no-browser":
            i += 1
        else:
            bad.append(a)
            i += 1
    return bad


def argval(name, default=None):
    if name in sys.argv:
        i = sys.argv.index(name) + 1
        if i >= len(sys.argv):
            raise SystemExit(f"{name} の値がありません。")
        return sys.argv[i]
    return default


if __name__ == "__main__":
    from console import safe_stdio
    safe_stdio()
    if "-h" in sys.argv or "--help" in sys.argv:
        print(USAGE)
        raise SystemExit(0)
    if "--excel" in sys.argv:
        raise SystemExit("--excel は廃止しました。DB は --db <ファイル> で指定します。")
    _bad = unknown_args(sys.argv[1:])
    if _bad:
        raise SystemExit("不明な引数: " + " ".join(_bad) + "\n\n" + USAGE)
    DB_PATH = Path(argval("--db", str(DB_PATH))).resolve()
    PORT = int(argval("--port", PORT))
    existed = DB_PATH.exists() and DB_PATH.stat().st_size > 0
    try:
        STORE = SqliteStore(DB_PATH)
    except Exception as e:
        raise SystemExit("起動できません: " + str(e))
    if existed:
        print("バックアップ:", backup_now())
    else:
        print("DB を新規に作成しました:", DB_PATH)
    if not STORE.list_matches():
        print("注意: 試合が登録されていません。STARTで記録するには、先に試合（matches）を登録してください。")
    init_log()
    try:
        server = Server(("127.0.0.1", PORT), Handler)
    except OSError as e:
        STORE.close()
        raise SystemExit(f"ポート {PORT} を使えません（{e}）。古い recorder が動いたままの可能性があります。"
                         "そのプロセスを終了するか、--port で別のポートを指定してください。")
    print("位置入力")
    print("DB:", DB_PATH)
    print("定義:", FD.MATRIX["version"])
    if C is None:
        print("注意: 画像モードは無効です（pip install numpy pillow）:", C_ERR)
    print(f"ブラウザ: http://127.0.0.1:{PORT}/  （終了は Ctrl+C）")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}/")).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        STORE.close()
