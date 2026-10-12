"""업로드 이미지 검증·정규화·메타데이터 잔존 검사 (상세설계 §10-4·6). 프레임워크·DB 비의존.

격리 프로세스(`app.core.jobs`)에서 실행하는 것을 전제로 한다. 입력은 JPEG·PNG만, 출력은 픽셀을 새로 만든
긴 변 2048 이하 JPEG이며 EXIF/GPS·XMP·IPTC·ICC·썸네일이 남지 않았는지 바이트 단위로 확인한다.
XML(XMP)은 파싱하지 않고 표지 바이트만 본다 (시큐어코딩가이드 입력데이터검증-부적절한 XML 외부개체 참조).
"""

import struct
import warnings
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 25_000_000
MAX_SIDE = 2048
JPEG_QUALITY = 90

# 선언 MIME → (시그니처, Pillow 형식). 파일명·확장자는 보지 않는다
# (시큐어코딩가이드 입력데이터검증-위험한 형식 파일 업로드)
_FORMATS = {
    "image/jpeg": (b"\xff\xd8\xff", "JPEG"),
    "image/png": (b"\x89PNG\r\n\x1a\n", "PNG"),
}
_PNG_META_CHUNKS = frozenset({b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"iCCP"})
_INFO_META_KEYS = frozenset({"exif", "icc_profile", "xmp", "photoshop", "comment", "XML:com.adobe.xmp"})
# Pillow가 손상·악성 입력에서 내는 예외들. 그 밖의 예외는 격리 프로세스의 비정상 종료로 처리된다
_DECODE_ERRORS = (
    OSError, ValueError, SyntaxError, EOFError, struct.error, MemoryError,
    Image.DecompressionBombError, Image.DecompressionBombWarning,
)


class ImageRejected(Exception):
    """허용하지 않는 입력. 사유 코드만 담고 입력 내용은 담지 않는다."""


@dataclass(frozen=True)
class NormalizedImage:
    jpeg: bytes
    width: int
    height: int
    input_metadata_found: bool


def normalize(data: bytes, declared_mime: str) -> NormalizedImage:
    if len(data) > MAX_BYTES:
        raise ImageRejected("too_large")
    fmt = _FORMATS.get(declared_mime)
    if fmt is None or not data.startswith(fmt[0]):
        raise ImageRejected("type")  # SVG·XML·GIF·MIME 불일치 모두 여기서 거부
    signature, pil_format = fmt
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)  # 폭탄 경고를 오류로 승격
        try:
            with Image.open(BytesIO(data), formats=[pil_format]) as im:
                width, height = im.size
                # 디코딩 전에 헤더 크기로 픽셀 수 상한 확인 (작은 파일·거대 픽셀 폭탄)
                if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
                    raise ImageRejected("pixels")
                if getattr(im, "n_frames", 1) != 1:
                    raise ImageRejected("frames")  # APNG·MPO 등 다중 프레임
                im.load()
                found = _input_metadata(im, data, pil_format)
                pixels = _fresh_rgb(ImageOps.exif_transpose(im))
        except _DECODE_ERRORS as exc:
            raise ImageRejected("decode") from exc
    pixels.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    out = BytesIO()
    pixels.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)  # exif·icc_profile 미지정
    jpeg = out.getvalue()
    assert_no_metadata(jpeg)
    return NormalizedImage(jpeg, pixels.width, pixels.height, found)


def _fresh_rgb(im: Image.Image) -> Image.Image:
    """원본 객체의 info·팔레트·프로파일을 물려받지 않도록 새 RGB 이미지에 픽셀만 옮긴다. 투명 영역은 흰색."""
    fresh = Image.new("RGB", im.size, (255, 255, 255))
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        rgba = im.convert("RGBA")
        fresh.paste(rgba, mask=rgba.getchannel("A"))
    else:
        fresh.paste(im.convert("RGB"))
    return fresh


def _input_metadata(im: Image.Image, data: bytes, pil_format: str) -> bool:
    """입력 메타데이터 존재 여부(기록용). 표지 바이트·Pillow info 키만 보고 내용은 해석하지 않는다."""
    if _INFO_META_KEYS & set(im.info):
        return True
    if pil_format == "PNG":
        return any(kind in _PNG_META_CHUNKS for kind, _ in _png_chunks(data))
    try:
        return any(_is_jpeg_metadata(marker, payload) for marker, payload in _jpeg_segments(data))
    except ImageRejected:
        return True  # 구조를 끝까지 읽지 못하면 보수적으로 '있음'


def assert_no_metadata(jpeg: bytes) -> None:
    """출력 JPEG에 메타데이터 세그먼트가 없음을 확인한다. 배포본 인코딩에서도 재사용한다 (상세설계 §6)."""
    if not jpeg.startswith(b"\xff\xd8"):
        raise ImageRejected("output")
    for marker, payload in _jpeg_segments(jpeg):
        if _is_jpeg_metadata(marker, payload):
            raise ImageRejected("metadata")


def _is_jpeg_metadata(marker: int, payload: bytes) -> bool:
    # APP0은 JFIF 헤더만 허용(JFXX 썸네일 거부). APP1(Exif/XMP)·APP2(ICC)·APP13(IPTC) 등 나머지 APPn과 COM 거부
    if marker == 0xE0:
        return not payload.startswith(b"JFIF\x00")
    return 0xE1 <= marker <= 0xEF or marker == 0xFE


def _jpeg_segments(data: bytes) -> list[tuple[int, bytes]]:
    """SOI 이후 EOI까지의 (마커, 내용) 목록. 엔트로피 부호 구간을 건너뛰므로 스캔 사이의 APPn도 찾는다."""
    segments: list[tuple[int, bytes]] = []
    i, n = 2, len(data)
    while i + 1 < n:
        if data[i] != 0xFF:
            raise ImageRejected("structure")
        marker = data[i + 1]
        if marker == 0xFF:  # 채움 바이트
            i += 1
            continue
        i += 2
        if marker == 0xD9:  # EOI
            return segments
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:  # 길이 없는 마커
            continue
        if i + 2 > n:
            raise ImageRejected("structure")
        length = int.from_bytes(data[i : i + 2], "big")
        if length < 2 or i + length > n:
            raise ImageRejected("structure")
        segments.append((marker, data[i + 2 : i + length]))
        i += length
        if marker == 0xDA:  # SOS 뒤 엔트로피 부호 구간: 다음 실제 마커(FF00·RST 제외)까지 이동
            i = _skip_entropy(data, i)
    raise ImageRejected("structure")  # EOI 없음


def _skip_entropy(data: bytes, i: int) -> int:
    """엔트로피 부호 구간 다음 실제 마커의 위치. 매 반복 i가 증가하는 유한 반복, 끝까지 없으면 거부."""
    n = len(data)
    while i < n:
        j = data.find(b"\xff", i)
        if j < 0 or j + 1 >= n:
            break
        nxt = data[j + 1]
        if nxt != 0x00 and not 0xD0 <= nxt <= 0xD7:
            return j
        i = j + 2
    raise ImageRejected("structure")


def _png_chunks(data: bytes) -> list[tuple[bytes, int]]:
    chunks: list[tuple[bytes, int]] = []
    i, n = 8, len(data)
    while i + 8 <= n:
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8]
        chunks.append((kind, length))
        if kind == b"IEND":
            break
        i += 12 + length
    return chunks
