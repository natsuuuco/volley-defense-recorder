"""テスト共通設定。src/ を import パスに追加する（リポジトリのルートから pytest を実行する）。

api フィクスチャ: メモリ上の DB（試合 M1 を登録済み）と、実際の HTTP サーバー。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))     # http_support など、テスト共通の補助

import http_support as HS          # noqa: E402
from store import SqliteStore      # noqa: E402


@pytest.fixture
def api(tmp_path, monkeypatch):
    store = SqliteStore(":memory:")
    store.add_match("M1", "2026-27", "team_a", "team_b", "2026-09-04", 20)
    srv, client = HS.start_server(store, tmp_path, monkeypatch)
    yield client
    HS.stop_server(srv, store)
