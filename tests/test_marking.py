"""배포 토큰 형식·해석 엄격성, 번호 삽입·메타데이터 잔존 (상세설계 §6)."""

import io

import pytest
from PIL import Image

from photoguard.marking import MarkingError, assert_no_metadata, format_token, new_token, parse_token, render

TOKEN = bytes.fromhex("0123456789abcdef")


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
    assert s == "0123-4567-89AB-CDEF"
    assert parse_token(s) == TOKEN
    assert parse_token("0123456789ABCDEF") == TOKEN
    assert parse_token("0123-4567-89ab-cdef") == TOKEN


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
    r, g, b = img.getpixel((10, 10))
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
