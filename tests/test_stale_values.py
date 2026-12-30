"""定義変更で廃止・改名した値が、コードや定義表に残っていないことを検査する（置換漏れの検出）。

背景: 定義 0.4.0 への変更で、recorder.py に旧値 旧値が残り、自動処理が働かなくなる状態があった。
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STALE = ["2nd", "3rd", "one_touch", "soft", "absorption", "back_attack", "inner"]
TARGETS = sorted(list((ROOT / "src").glob("*.py")) + [ROOT / "src" / "recorder.html", ROOT / "config" / "field_matrix.json"])


@pytest.mark.parametrize("path", [p for p in TARGETS], ids=lambda p: p.name)
def test_no_stale_definition_values(path):
    pat = re.compile(r"""["'](%s)["']""" % "|".join(map(re.escape, STALE)))
    hits = [(i, m.group(1)) for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            for m in pat.finditer(line)]
    assert not hits, f"{path.name}: 旧値が残っています（行, 値）: {hits[:5]}"
