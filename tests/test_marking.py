"""배포 토큰 형식·해석 엄격성, 번호 삽입·메타데이터 잔존 (상세설계 §6)."""

import io

import pytest
from PIL import Image, ImageChops

from photoguard.marking import (
    THUMB_LONG_SIDE,
    MarkingError,
    _layout,
    assert_no_metadata,
    format_token,
    new_token,
    parse_token,
    render,
)

TOKEN = bytes(range(0x10, 0x90, 0x10))  # 1020-3040-5060-7080 (형식 시험용 고정 식별자, 비밀 아님)


def _jpeg(w=1200, h=800, exif=True) -> bytes:
    img = Image.new("RGB", (w, h), (40, 120, 200))
    buf = io.BytesIO()
    kwargs = {}
    if exif:
        e = Image.Exif()
        e[0x010F] = "SecretCam"  # Make
        kwargs = {"exif": e.tobytes(), "icc_profile": b"\x00" * 128}
    img.save(buf, "JPEG", quality=90, **kwargs)
    return buf.getvalue()


def test_token_format_and_roundtrip():
    t = new_token()
    assert len(t) == 8 and new_token() != t
    s = format_token(TOKEN)
    assert s == "1020-3040-5060-7080"
    assert parse_token(s) == TOKEN
    assert parse_token(s.replace("-", "")) == TOKEN
    assert parse_token(format_token(bytes(range(0xA0, 0xA8))).lower()) == bytes(range(0xA0, 0xA8))


@pytest.mark.parametrize("bad", [
    "", "0123-4567-89AB-CDE", "0123456789ABCDEF0", "0123-456789AB-CDEF", "0123-4567-89AB-CDEG",
    " 0123456789ABCDEF", "0123 4567 89AB CDEF", "０123456789ABCDEF", "0x23456789ABCDEF", "0123-4567-89AB-CDEF-",
])
def test_parse_token_is_strict(bad):
    with pytest.raises(ValueError):
        parse_token(bad)


def test_render_marks_pixels_and_strips_metadata():
    src = _jpeg()
    with pytest.raises(MarkingError):
        assert_no_metadata(src)  # 입력에는 Exif·ICC가 있다
    out = render(src, TOKEN, "full")
    assert_no_metadata(out)
    img = Image.open(io.BytesIO(out))
    assert img.size == (1200, 800)
    assert not img.info.get("exif") and not img.info.get("icc_profile")
    # 우하단에 대비 상자(검정)와 번호가 들어갔고, 좌상단은 원래 색 그대로
    corner = img.crop((1200 - 300, 800 - 60, 1200, 800)).convert("L").getextrema()
    assert corner[0] < 40 and corner[1] > 215
    r, _g, b = img.getpixel((10, 10))
    assert abs(r - 40) < 10 and abs(b - 200) < 10
    assert out != render(src, bytes(8), "full")  # 번호가 다르면 픽셀이 다르다


def test_render_thumb_size():
    out = render(_jpeg(1200, 800, exif=False), TOKEN, "thumb")
    assert Image.open(io.BytesIO(out)).size == (480, 320)


def test_render_rejects_non_jpeg_and_oversize():
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, "PNG")
    with pytest.raises(MarkingError):
        render(buf.getvalue(), TOKEN, "full")
    with pytest.raises(MarkingError):
        render(_jpeg(2049, 10, exif=False), TOKEN, "full")


def _diff_bbox(a: bytes, b: bytes):
    """두 배포본에서 크게 달라진 픽셀(번호 글자)의 영역. JPEG 압축 잡음은 문턱값으로 걸러낸다."""
    ia, ib = Image.open(io.BytesIO(a)), Image.open(io.BytesIO(b))
    assert ia.size == ib.size
    return ia.size, ImageChops.difference(ia, ib).convert("L").point(lambda v: 255 if v > 64 else 0).getbbox()


@pytest.mark.parametrize("size", ["thumb", "full"])
@pytest.mark.parametrize("wh", [(20, 100), (100, 100), (80, 800), (100, 20), (320, 240), (2048, 1536)])
def test_full_token_is_inside_output_for_every_size(wh, size):
    """작은·세로로 긴 사진에서도 번호 전체가 잘리지 않는다 (R4-F8): 첫 자리·끝 자리만 다른 번호도 서로 다른 픽셀."""
    src = _jpeg(*wh, exif=False)
    base = render(src, TOKEN, size)
    w, h = Image.open(io.BytesIO(src)).size
    if size == "thumb" and max(w, h) > THUMB_LONG_SIDE:
        scale = THUMB_LONG_SIDE / max(w, h)
        w, h = round(w * scale), round(h * scale)
    (cw, ch), (x0, y0, x1, y1), _, _ = _layout(w, h, format_token(TOKEN))
    assert 0 <= x0 < x1 <= cw and 0 <= y0 < y1 <= ch
    for other in (TOKEN[:-1] + bytes([TOKEN[-1] ^ 0x01]), bytes([TOKEN[0] ^ 0x10]) + TOKEN[1:]):
        out_size, bbox = _diff_bbox(base, render(src, other, size))
        assert out_size == (cw, ch)
        assert bbox is not None  # 달라진 자리가 출력에 남아 있다
        # 달라진 글자는 번호 상자 안에만 있다 (캔버스 밖으로 잘리지 않음)
        assert x0 <= bbox[0] and bbox[2] <= x1 and y0 <= bbox[1] and bbox[3] <= y1
    assert_no_metadata(base)
