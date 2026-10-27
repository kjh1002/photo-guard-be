"""비가시 표식 왕복·내성 (DB 불필요: pytest --noconftest 로도 실행 가능)."""

import io

import numpy as np
import pytest
from PIL import Image

from photoguard import invisible
from photoguard.image import normalize, read_marks

TOKEN = bytes.fromhex("a1b2c3d4e5f60718")
KEY = bytes(range(32))  # 시험용 배치 키 (운영은 Settings.invisible_key)
OTHER_KEY = bytes(range(1, 33))


def scene(seed: int = 7, size: tuple[int, int] = (640, 480)) -> bytes:
    """질감이 있는 합성 사진: 그라데이션 + 도형 + 잡음 (단색은 DCT 계수가 0이라 시험이 안 된다)."""
    rng = np.random.default_rng(seed)
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]
    base = 110 + 50 * np.sin(xx / 37.0) + 35 * np.cos(yy / 23.0) + rng.normal(0, 28, (h, w))
    base += 25 * np.sin(xx / 2.7) * np.cos(yy / 3.1)  # 잔무늬: 표식을 숨길 질감
    for _ in range(12):
        cx, cy, r = rng.integers(0, w), rng.integers(0, h), rng.integers(20, 90)
        base[(xx - cx) ** 2 + (yy - cy) ** 2 < r * r] += rng.integers(-70, 70)
    rgb = np.stack([base, base * 0.9 + 10, base * 0.8 + 20], axis=-1)
    out = io.BytesIO()
    Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB").save(out, "JPEG", quality=92)
    return out.getvalue()


def resave(jpeg: bytes, quality: int, scale: float = 1.0) -> bytes:
    with Image.open(io.BytesIO(jpeg)) as im:
        img = im.convert("RGB")
        if scale != 1.0:
            img = img.resize((round(img.width * scale), round(img.height * scale)), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=quality)
        return out.getvalue()


def test_embed_extract_roundtrip_on_array():
    y = np.asarray(Image.open(io.BytesIO(scene())).convert("L"), dtype=np.float32)
    marked = invisible.embed(y, TOKEN, KEY)
    assert marked.shape == y.shape and np.abs(marked - y).max() < 40
    token, agreement = invisible.extract(marked, KEY)
    assert token == TOKEN and agreement > 0.9


def test_mark_survives_jpeg_pipeline_and_resave():
    marked = normalize(scene(), "image/jpeg", TOKEN, KEY).jpeg
    (w, h, token, agreement), = read_marks(marked, [], KEY)
    assert token == TOKEN and agreement > 0.9
    (_, _, token75, agreement75), = read_marks(resave(marked, 75), [], KEY)
    assert token75 == TOKEN and agreement75 > 0.8


def test_mark_recovered_after_downscale_by_restoring_size():
    marked = normalize(scene(size=(800, 600)), "image/jpeg", TOKEN, KEY).jpeg
    small = resave(marked, 85, scale=0.8)
    results = read_marks(small, [(800, 600)], KEY)
    restored = [r for r in results if r[:2] == (800, 600)]
    assert results[0][:2] == (640, 480) and len(restored) == 1
    assert restored[0][2] == TOKEN and restored[0][3] > 0.6


def test_cropped_photo_is_recovered_by_grid_and_phase_search():
    marked = normalize(scene(size=(800, 600)), "image/jpeg", TOKEN, KEY).jpeg
    with Image.open(io.BytesIO(marked)) as im:
        cropped = im.convert("RGB").crop((123, 77, 700, 560))
        out = io.BytesIO()
        cropped.save(out, "JPEG", quality=85)
    results = read_marks(out.getvalue(), [], KEY)
    assert results[0][2] != TOKEN  # 격자가 어긋나 바로는 못 읽는다
    assert TOKEN in [r[2] for r in results] and len(results) <= 65 and results[-1][3] > 0.6


def test_unmarked_image_yields_no_token_match():
    plain = normalize(scene(seed=3), "image/jpeg").jpeg
    results = read_marks(plain, [], KEY)
    assert TOKEN not in [r[2] for r in results] and results[0][3] < 0.8


def test_output_has_no_metadata_and_pixels_change_little():
    plain = normalize(scene(), "image/jpeg").jpeg
    marked = normalize(scene(), "image/jpeg", TOKEN, KEY).jpeg
    a = np.asarray(Image.open(io.BytesIO(plain)).convert("L"), dtype=np.int16)
    b = np.asarray(Image.open(io.BytesIO(marked)).convert("L"), dtype=np.int16)
    assert np.abs(a - b).mean() < 4.0


def test_wrong_key_cannot_read_or_forge_token():
    """보안점검 2026-10-27: 키가 다르면 같은 사진에서 토큰이 읽히지 않고, 다른 키로 넣은 표식은 운영 키로 그 토큰으로 읽히지 않는다."""
    marked = normalize(scene(), "image/jpeg", TOKEN, KEY).jpeg
    assert TOKEN not in [r[2] for r in read_marks(marked, [], OTHER_KEY)]
    forged = normalize(scene(), "image/jpeg", TOKEN, OTHER_KEY).jpeg
    assert TOKEN not in [r[2] for r in read_marks(forged, [], KEY)]


def test_key_changes_placement_only_not_strength():
    """키는 비트 배치만 바꾼다: 삽입 세기(평균·최대 변화량)와 크기는 키와 무관하다 → 화질은 키 도입 전과 같다."""
    y = np.asarray(Image.open(io.BytesIO(scene())).convert("L"), dtype=np.float32)
    a, b = invisible.embed(y, TOKEN, KEY) - y, invisible.embed(y, TOKEN, OTHER_KEY) - y
    assert a.shape == b.shape == y.shape and not np.array_equal(a, b)
    assert abs(np.abs(a).mean() - np.abs(b).mean()) < 0.1 and abs(a.mean()) < 0.05 and abs(b.mean()) < 0.05


@pytest.mark.parametrize("bad", [b"", b"\x00" * 15])
def test_short_key_is_rejected(bad):
    with pytest.raises(ValueError):
        invisible.embed(np.zeros((640, 480)), TOKEN, bad)
    with pytest.raises(ValueError):
        invisible.extract(np.zeros((640, 480)), bad)


def test_tiny_image_is_left_untouched():
    y = np.full((100, 100), 128.0)
    assert np.array_equal(invisible.embed(y, TOKEN, KEY), y)
    assert invisible.extract(y, KEY) == (bytes(8), 0.0)


@pytest.mark.parametrize("bad", [b"", b"\x00" * 7, b"\x00" * 9])
def test_token_length_is_enforced(bad):
    with pytest.raises(ValueError):
        invisible.embed(np.zeros((64, 64)), bad, KEY)
