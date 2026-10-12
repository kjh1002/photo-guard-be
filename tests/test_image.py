"""업로드 이미지 검증·정규화 순수 시험 (상세설계 §10·§14 파일 항목)."""

import io
import struct
import zlib

import pytest
from PIL import Image

from photoguard.image import ImageRejected, assert_no_metadata, normalize


def jpeg(size=(64, 48), **save) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (200, 100, 50)).save(out, "JPEG", **save)
    return out.getvalue()


def png(size=(64, 48), mode="RGB", **save) -> bytes:
    out = io.BytesIO()
    Image.new(mode, size).save(out, "PNG", **save)
    return out.getvalue()


def _exif_with_gps() -> bytes:
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"  # Make
    exif[0x8825] = {1: "N", 2: (37.0, 33.0, 0.0)}  # GPSInfo
    return exif.tobytes()


def test_valid_jpeg_and_png_are_normalized():
    for data, mime in ((jpeg(), "image/jpeg"), (png(), "image/png")):
        out = normalize(data, mime)
        assert out.jpeg.startswith(b"\xff\xd8\xff") and (out.width, out.height) == (64, 48)
        assert not out.input_metadata_found


def test_spoofed_type_and_mime_mismatch_rejected():
    with pytest.raises(ImageRejected):
        normalize(png(), "image/jpeg")  # PNG 내용 + JPEG 선언
    with pytest.raises(ImageRejected):
        normalize(jpeg(), "image/png")
    with pytest.raises(ImageRejected):
        normalize(jpeg(), "image/gif")


def test_svg_xml_and_gif_rejected():
    svg = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><svg>&e;</svg>'
    for mime in ("image/svg+xml", "image/png", "image/jpeg"):
        with pytest.raises(ImageRejected):
            normalize(svg, mime)
    gif = io.BytesIO()
    Image.new("RGB", (8, 8)).save(gif, "GIF")
    with pytest.raises(ImageRejected):
        normalize(gif.getvalue(), "image/png")


def test_corrupt_and_truncated_files_rejected():
    with pytest.raises(ImageRejected):
        normalize(b"\xff\xd8\xff" + b"\x00" * 100, "image/jpeg")
    with pytest.raises(ImageRejected):
        normalize(jpeg((256, 256))[:300], "image/jpeg")
    with pytest.raises(ImageRejected):
        normalize(png((256, 256))[:60], "image/png")


def test_animated_png_rejected():
    out = io.BytesIO()
    frames = [Image.new("RGB", (16, 16), c) for c in ((255, 0, 0), (0, 255, 0))]
    frames[0].save(out, "PNG", save_all=True, append_images=frames[1:])
    with pytest.raises(ImageRejected):
        normalize(out.getvalue(), "image/png")


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def test_decompression_bomb_rejected_before_decode():
    # 헤더만 거대한 픽셀 수를 선언한 작은 PNG (25MP 초과)
    ihdr = struct.pack(">IIBBBBB", 10000, 10000, 8, 2, 0, 0, 0)
    bomb = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(b"")) + _chunk(b"IEND", b"")
    assert len(bomb) < 100
    with pytest.raises(ImageRejected):
        normalize(bomb, "image/png")


def test_oversized_input_rejected():
    with pytest.raises(ImageRejected):
        normalize(b"\xff\xd8\xff" + b"\x00" * (10 * 1024 * 1024), "image/jpeg")


def test_exif_gps_input_detected_and_output_has_no_metadata():
    data = jpeg(exif=_exif_with_gps(), icc_profile=b"\x00" * 128, comment=b"secret")
    out = normalize(data, "image/jpeg")
    assert out.input_metadata_found
    assert b"Exif" not in out.jpeg and b"ICC_PROFILE" not in out.jpeg and b"secret" not in out.jpeg
    assert_no_metadata(out.jpeg)
    assert "exif" not in Image.open(io.BytesIO(out.jpeg)).info


def test_png_text_chunk_detected():
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("Comment", "GPS 37.5")
    assert normalize(png(pnginfo=info), "image/png").input_metadata_found


def test_long_side_capped_at_2048():
    out = normalize(jpeg((5000, 1000)), "image/jpeg")
    assert (out.width, out.height) == (2048, 410)


def test_output_check_detects_metadata_segments():
    with pytest.raises(ImageRejected):
        assert_no_metadata(jpeg(exif=_exif_with_gps()))
    with pytest.raises(ImageRejected):
        assert_no_metadata(jpeg(icc_profile=b"\x00" * 128))
    xmp = jpeg()
    xmp = xmp[:2] + b"\xff\xe1" + struct.pack(">H", 2 + 29) + b"http://ns.adobe.com/xap/1.0/\x00" + xmp[2:]
    with pytest.raises(ImageRejected):
        assert_no_metadata(xmp)
    assert_no_metadata(jpeg())


def test_entropy_scan_without_following_marker_rejected():
    # SOS 이후 실제 마커 없이 끝나는 입력: 채움(FF00)·RST만 있거나 EOI가 없으면 유한 반복 후 거부
    body = jpeg()
    sos = body.index(b"\xff\xda")
    length = int.from_bytes(body[sos + 2 : sos + 4], "big")
    head = body[: sos + 2 + length]
    for tail in (b"\x12\x34", b"\xff\x00\xff\xd0\x00", b"\xff", b""):
        with pytest.raises(ImageRejected):
            assert_no_metadata(head + tail)
    assert_no_metadata(head + b"\xff\x00\xff\xd3\x00\xff\xd9")  # 채움·RST를 건너뛰고 EOI 도달
