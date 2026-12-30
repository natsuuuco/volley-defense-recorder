"""HTTP テスト・通しテスト共通の補助（サーバー起動、API クライアント、入力例）。

  srv, client = start_server(store, tmp_path, monkeypatch)

recorder.py のグローバル（STORE、ログ、バックアップ、設定）を、テスト用の値に差し替えてから、
実際の HTTP サーバーを空きポートで起動する。差し替えは monkeypatch が、テストの終了時に元へ戻す。
実際の data/ と config/ には触れない（位置ログ・バックアップ・設定の保存先は tmp_path）。
"""
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import court_geom as G
import fields as FD
import recorder as R


def sample_fields(at, **override):
    """action_type の必須項目（R）を、先頭の値などで埋めた入力例。"""
    out = {}
    for f in FD.applicable(at):
        if FD.rule(f["name"], at) == "R":
            k = f["kind"]
            out[f["name"]] = f["values"][0] if k == "enum" else "3" if k in ("int", "int_or_none") else "x"
    out.update(override)
    return out


class Client:
    def __init__(self, port, store, tmp):
        self.port, self.store, self.tmp = port, store, tmp

    def call(self, method, path, data=None):
        body = None if data is None else json.dumps(data).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def post(self, path, data):
        return self.call("POST", path, data)

    def get(self, path):
        return self.call("GET", path)

    def start(self, **kw):
        d = {"position_type": "start", "match_id": "M1", "set": "1", "rally_seq": "1", "timestamp": "0:42:57",
             "score_us": "3", "score_them": "2", "action_type": "dig", "position": {"x": 0.5, "y": 0.5},
             "fields": sample_fields("dig")}
        d.update(kw)
        return self.post("/confirm", d)


def start_server(store, tmp_path, monkeypatch, server_class=ThreadingHTTPServer):
    """recorder のグローバルを tmp_path に向けて差し替え、HTTP サーバーを起動する。戻り値は (サーバー, Client)。"""
    monkeypatch.setattr(R, "STORE", store)
    monkeypatch.setattr(R, "LOG_CSV", tmp_path / "position_log.csv")
    monkeypatch.setattr(R, "BACKUP_DIR", tmp_path / "backup")
    monkeypatch.setattr(R, "CREATED_IDS", set())
    monkeypatch.setattr(R, "EDIT_BACKED_UP", False)
    monkeypatch.setattr(R, "SETTINGS", dict(G.DEFAULT_SETTINGS))
    srv = server_class(("127.0.0.1", 0), R.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, Client(srv.server_address[1], store, tmp_path)


def stop_server(srv, store):
    srv.shutdown()
    srv.server_close()
    store.close()
