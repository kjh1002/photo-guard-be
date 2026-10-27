"""비가시 표식 측정 (기획서 2.7 채택 기준). 사진 N장 × 토큰 10개를 조건별로 돌려 식별률·오탐·시간을 표로 낸다.

    python scripts/wm_bench.py --photos ~/bench-photos --out docs/개발/워터마크_측정.md   # AI 생성 사진 10장
    python scripts/wm_bench.py --synthetic --out /tmp/wm.md                           # 합성 질감 10장 (스모크)

판정은 64비트 정확 일치만 성공으로 센다. 축소 조건은 원 크기로 되돌려 읽는 실제 조회 경로와 같다.
"""

import argparse
import io
import secrets
import statistics
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from photoguard.image import normalize, read_marks  # noqa: E402

TOKENS = 10
KEY = bytes(range(32))  # 측정용 배치 키. 화질·식별률은 키와 무관 (tests/test_invisible.py)
UNMARKED = 100


def synthetic(seed: int, size=(1600, 1200)) -> bytes:
    rng = np.random.default_rng(seed)
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]
    base = 110 + 55 * np.sin(xx / (23 + seed * 3)) + 45 * np.cos(yy / (31 + seed)) + rng.normal(0, 28, (h, w))
    base += 25 * np.sin(xx / 2.7) * np.cos(yy / 3.1)
    for _ in range(40):
        cx, cy, r = rng.integers(0, w), rng.integers(0, h), rng.integers(20, 160)
        base[(xx - cx) ** 2 + (yy - cy) ** 2 < r * r] += rng.integers(-70, 70)
    rgb = np.stack([base, base * 0.93 + 8, base * 0.85 + 18], axis=-1)
    out = io.BytesIO()
    Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB").save(out, "JPEG", quality=92)
    return out.getvalue()


def load_photos(args) -> list[tuple[str, bytes, str]]:
    if args.synthetic:
        return [(f"synthetic-{i}", synthetic(i), "image/jpeg") for i in range(10)]
    files = sorted(p for p in Path(args.photos).iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    if not files:
        sys.exit("no photos")
    return [(p.name, p.read_bytes(), "image/png" if p.suffix.lower() == ".png" else "image/jpeg") for p in files]


def transform(jpeg: bytes, kind: str) -> bytes:
    with Image.open(io.BytesIO(jpeg)) as im:
        img = im.convert("RGB")
        w, h = img.size
        quality = 90
        if kind == "jpeg75":
            quality = 75
        elif kind in ("scale80", "scale80+jpeg75"):
            img = img.resize((round(w * 0.8), round(h * 0.8)), Image.Resampling.LANCZOS)
            quality = 75 if kind.endswith("jpeg75") else 90
        elif kind == "messenger":  # 메신저 전송 모사: 면적 평균(BOX) 축소 50% + JPEG 70
            img = img.resize((round(w * 0.5), round(h * 0.5)), Image.Resampling.BOX)
            quality = 70
        elif kind == "crop70":
            dx, dy = round(w * 0.15), round(h * 0.15)
            img = img.crop((dx, dy, w - dx, h - dy))
        elif kind == "capture":
            png = io.BytesIO()
            img.save(png, "PNG")
            img = Image.open(png).convert("RGB")
            quality = 85
        out = io.BytesIO()
        img.save(out, "JPEG", quality=quality)
        return out.getvalue()


CONDITIONS = ["none", "jpeg75", "scale80", "scale80+jpeg75", "messenger", "crop70", "capture"]
TARGETS = {"none": 100, "jpeg75": 95, "scale80": 95}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--photos")
    ap.add_argument("--synthetic", action="store_true")
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", default=None, help="결과 문서에 적을 입력 설명 (경로 대신)")
    args = ap.parse_args()
    if not args.synthetic and not args.photos:
        sys.exit("--photos DIR or --synthetic")
    photos = load_photos(args)

    embed_ms: list[float] = []
    extract_ms: list[float] = []
    hits = {c: 0 for c in CONDITIONS}
    trials = 0
    ledger: set[bytes] = set()
    for _name, data, mime in photos:
        for _ in range(TOKENS):
            token = secrets.token_bytes(8)
            ledger.add(token)
            t0 = time.perf_counter()
            marked = normalize(data, mime, token, KEY)
            embed_ms.append((time.perf_counter() - t0) * 1000)
            trials += 1
            for cond in CONDITIONS:
                variant = marked.jpeg if cond == "none" else transform(marked.jpeg, cond)
                t0 = time.perf_counter()
                results = read_marks(variant, [(marked.width, marked.height)], KEY)
                extract_ms.append((time.perf_counter() - t0) * 1000)
                if any(r[2] == token for r in results):
                    hits[cond] += 1

    false_hits = 0
    for i in range(UNMARKED):
        src = photos[i % len(photos)]
        plain = normalize(src[1], src[2]).jpeg if i < len(photos) else synthetic(1000 + i, (800, 600))
        for r in read_marks(plain, [], KEY):
            if r[2] in ledger:
                false_hits += 1

    p95 = lambda xs: statistics.quantiles(xs, n=20)[-1] if len(xs) >= 20 else max(xs)  # noqa: E731
    lines = [
        "# 비가시 표식 측정 결과", "",
        f"- 사진 {len(photos)}장 × 토큰 {TOKENS}개 = {trials}개 표식본, 조건 {len(CONDITIONS)}개. "
        f"판정 = 64비트 정확 일치. 축소 조건은 원 크기로 되돌려 읽음 (조회 API와 동일).",
        f"- 입력: {'합성 질감 이미지 (스모크용, 실제 사진 아님)' if args.synthetic else (args.label or args.photos)}", "",
        "| 조건 | 식별 | 기준 | 판정 |", "|---|---|---|---|",
    ]
    for cond in CONDITIONS:
        target = TARGETS.get(cond)
        verdict = "-" if target is None else ("통과" if hits[cond] >= target * trials // 100 else "미달")
        lines.append(f"| {cond} | {hits[cond]}/{trials} | {'≥' + str(target) + '/100' if target else '공개'} | {verdict} |")
    lines += [
        "",
        f"- 무표식 {UNMARKED}장 오탐: {false_hits}건 (기준 0)",
        f"- 삽입 p95: {p95(embed_ms):.0f} ms, 추출(후보 2개) p95: {p95(extract_ms):.0f} ms (기준 2초, 측정 PC 기준)",
    ]
    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
