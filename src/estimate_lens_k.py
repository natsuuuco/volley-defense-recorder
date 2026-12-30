"""会場のレンズ歪み k を、複数の画面ショットから推定して会場プロファイルに保存する。

  python src/estimate_lens_k.py 画像1.png 画像2.png ...  [--profile example_venue] [--save]
    ・画像: 両エンドラインと両アタックラインが見える（8基準点が取れる）画面ショットを5枚以上
    ・--save を付けると、中央値を venue_profiles.json の該当プロファイル(lens_k)に書き込む
新しい会場は、先に画面上の「会場プロファイル登録」で色を登録してから実行する。
推定値が画像ごとに大きくばらつく場合（目安: 標準偏差 0.005 超）は、ズームやカメラが変わっている可能性があるため保存しない。
"""
import json, sys
from pathlib import Path
import numpy as np
import court_calib as C

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent


def _config(name):
    """config/ を優先し、無ければこのファイルと同じフォルダを探す（平らに置いても動く）。"""
    for d in (ROOT / "config", BASE):
        if (d / name).exists():
            return d / name
    return (ROOT / "config" if (ROOT / "config").is_dir() else BASE) / name


PROFILES = _config("venue_profiles.json")
args = [a for a in sys.argv[1:] if not a.startswith("--")]
prof_name = sys.argv[sys.argv.index("--profile") + 1] if "--profile" in sys.argv else "example_venue"
if prof_name in args:
    args.remove(prof_name)
profs = json.loads(PROFILES.read_text(encoding="utf-8"))
prof = profs[prof_name]
ks = []
for p in args:
    a = np.array(C.Image.open(p).convert("RGB")).astype(int)
    try:
        raw, c = C.extract_points(a, prof)
        est = C.estimate_k(raw, c)
    except Exception as e:
        print(f"{Path(p).name}: 検出失敗 ({e})"); continue
    if est is None:
        print(f"{Path(p).name}: 8基準点が取れないため推定不可"); continue
    print(f"{Path(p).name}: k={est[0]:+.4f}  8点rms {est[2]:.2f}px → {est[1]:.2f}px")
    ks.append(est[0])
if not ks:
    raise SystemExit("推定できた画像がありません。")
med, sd = float(np.median(ks)), float(np.std(ks))
print(f"\n{len(ks)}枚  中央値 k={med:+.4f}  標準偏差 {sd:.4f}")
if "--save" in sys.argv:
    if sd > 0.005:
        raise SystemExit("ばらつきが大きいため保存しません。")
    profs[prof_name]["lens_k"] = round(med, 4)
    PROFILES.write_text(json.dumps(profs, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{prof_name} の lens_k を {round(med, 4)} に保存しました。")
