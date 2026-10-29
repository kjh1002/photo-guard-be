"""업로드 이미지 검증·정규화·메타데이터 잔존 검사 (상세설계 §10-4·6). 프레임워크·DB 비의존.

격리 프로세스(`app.core.jobs`)에서 실행하는 것을 전제로 한다. 입력은 JPEG·PNG만, 출력은 픽셀을 새로 만든
긴 변 2048 이하 JPEG이며 EXIF/GPS·XMP·IPTC·ICC·썸네일이 남지 않았는지 바이트 단위로 확인한다.
XML(XMP)은 파싱하지 않고 표지 바이트만 본다 (시큐어코딩가이드 입력데이터검증-부적절한 XML 외부개체 참조).
"""

import struct
import warnings
from dataclasses import dataclass
from io import BytesIO

import numpy as np
from PIL import Image, ImageOps

from photoguard import invisible

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 25_000_000
MAX_SIDE = 2048
JPEG_QUALITY = 90
MAX_TRACE_SIZES = 16
_LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)  # JPEG 밝기 가중치
SEARCH_BELOW = 0.8  # 원 크기 추출 일치율이 이보다 낮으면 잘라낸 사진으로 보고 정렬·위상을 탐색한다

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
    fingerprint: bytes


def normalize(data: bytes, declared_mime: str, token: bytes | None = None, key: bytes = b"") -> NormalizedImage:
    """검증·정규화. token이 있으면 저장 전에 밝기 채널에 키로 배치한 비가시 표식을 넣는다 (인코딩은 한 번)."""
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
    if token is not None:
        pixels = _with_mark(pixels, token, key)
    out = BytesIO()
    pixels.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)  # exif·icc_profile 미지정
    jpeg = out.getvalue()
    assert_no_metadata(jpeg)
    return NormalizedImage(jpeg, pixels.width, pixels.height, found, fingerprint(pixels))


def _luma(rgb: Image.Image) -> np.ndarray:
    return np.asarray(rgb, dtype=np.float32) @ _LUMA


def _with_mark(rgb: Image.Image, token: bytes, key: bytes) -> Image.Image:
    """밝기 변화량만 세 채널에 똑같이 더한다 → 색상(Cb·Cr)은 그대로, 정수 YCbCr 왕복에 의한 치우침도 없다."""
    pixels = np.asarray(rgb, dtype=np.float32)
    y = pixels @ _LUMA
    delta = (invisible.embed(y, token, key) - y).astype(np.float32)
    out = np.clip(np.rint(pixels + delta[..., None]), 0, 255).astype(np.uint8)
    return Image.fromarray(out, "RGB")


def read_marks(jpeg: bytes, sizes: list[tuple[int, int]], key: bytes) -> list[tuple[int, int, bytes, float]]:
    """정규화된 JPEG에서 토큰 후보를 키로 읽는다: 현재 크기 먼저, 그다음 주어진 크기로 되돌려(축소된 유출본 대응) 다시 읽는다.
    현재 크기에서 일치율이 낮으면 잘라낸 사진으로 보고 격자·위상 후보(최대 64개)를 더한다.
    반환 (폭, 높이, 토큰, 일치율) 목록, 최대 (MAX_TRACE_SIZES + 1) × 64개. 어느 토큰이 맞는지는 원장과 대조한다."""
    try:
        with Image.open(BytesIO(jpeg), formats=["JPEG"]) as im:
            if max(im.size) > MAX_SIDE:
                raise ImageRejected("size")
            base = im.convert("RGB")
    except _DECODE_ERRORS as exc:
        raise ImageRejected("decode") from exc
    found: list[tuple[int, int, bytes, float]] = []
    seen: set[tuple[int, int]] = set()
    for size in [base.size, *sizes][: MAX_TRACE_SIZES + 1]:
        if size in seen or min(size) < 1 or max(size) > MAX_SIDE:
            continue
        seen.add(size)
        img = base if size == base.size else base.resize(size, Image.Resampling.LANCZOS)
        y = _luma(img)
        token, agreement = invisible.extract(y, key)
        found.append((size[0], size[1], token, agreement))
        if size == base.size and agreement < SEARCH_BELOW:
            tokens, agreement = invisible.extract_search(y, key)
            found.extend((size[0], size[1], t, agreement) for t in tokens)
    return found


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


FINGERPRINT_SIDE = 16
FINGERPRINT_MAX_DISTANCE = 40


def fingerprint(rgb: Image.Image) -> bytes:
    g = np.asarray(rgb.convert("L").resize((FINGERPRINT_SIDE + 1, FINGERPRINT_SIDE), Image.Resampling.BOX), dtype=np.int16)
    return np.packbits((g[:, 1:] > g[:, :-1]).ravel()).tobytes()


def fingerprint_matches(stored: bytes | None, observed: bytes) -> bool:
    if stored is None or len(stored) != len(observed):
        return False
    return (int.from_bytes(stored, "big") ^ int.from_bytes(observed, "big")).bit_count() <= FINGERPRINT_MAX_DISTANCE
