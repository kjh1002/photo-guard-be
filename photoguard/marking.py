"""배포 토큰과 수령자별 가시 배포번호 삽입 (상세설계 §6, 기획서 2.3). 프레임워크·DB 비의존.

- 토큰은 `secrets` 64비트 난수다 (시큐어코딩가이드 보안기능-적절하지 않은 난수값 사용).
- 토큰은 식별자일 뿐 권한이 아니다. 출처 조회는 DB의 승인된 발급 행과 정확히 일치할 때만 결과를 낸다.
- 배포본은 항상 이 모듈의 render()를 거친다. 공통본을 그대로 돌려주는 함수는 두지 않는다.
"""

import io
import re
import secrets
from typing import Literal

from PIL import Image, ImageDraw, ImageFont

from photoguard import image

TOKEN_BYTES = 8
THUMB_LONG_SIDE = 480
STORED_LONG_SIDE = 2048  # 저장본은 정규화 단계에서 이미 긴 변 ≤ 2048 (상세설계 §10-6)
JPEG_QUALITY = 88
MIN_FONT_PX = 12  # 번호 판독 하한. 이보다 작게 줄이지 않는다

# 대시 없는 16자리 또는 XXXX-XXXX-XXXX-XXXX만 허용. ASCII 16진만 (전각 숫자 등 거부)
_TOKEN_RE = re.compile(r"[0-9A-F]{16}|[0-9A-F]{4}(?:-[0-9A-F]{4}){3}", re.IGNORECASE)

# 출력 잔존 검사 대상: APP1(Exif/XMP), APP2(ICC), APP13(IPTC) (상세설계 §6·§10-6)


class MarkingError(ValueError):
    """렌더링·잔존 검사 실패. 호출자는 고정 오류로 응답하고 어떤 바이트도 보내지 않는다."""


def new_token() -> bytes:
    return secrets.token_bytes(TOKEN_BYTES)


def format_token(token: bytes) -> str:
    if len(token) != TOKEN_BYTES:
        raise ValueError("token must be 8 bytes")
    h = token.hex().upper()
    return "-".join(h[i : i + 4] for i in range(0, 16, 4))


def parse_token(value: str) -> bytes:
    """외부 입력 배포번호를 엄격히 해석한다 (시큐어코딩가이드 입력데이터검증). 실패 시 ValueError."""
    if not isinstance(value, str) or _TOKEN_RE.fullmatch(value) is None:
        raise ValueError("invalid token")
    return bytes.fromhex(value.replace("-", ""))


def assert_no_metadata(jpeg: bytes) -> None:
    """배포본에도 업로드 정규화와 같은(더 엄격한) 메타데이터 잔존 검사를 적용한다 — 검사 로직은 한 곳 (image.py)."""
    try:
        image.assert_no_metadata(jpeg)
    except image.ImageRejected as exc:
        raise MarkingError("metadata segment present") from exc


def _layout(w: int, h: int, label: str):
    """번호 상자 배치를 계산한다. 반환: (캔버스 크기, 상자 (x0, y0, x1, y1), 글자 원점, 글꼴).

    판독 가능한 최소 글꼴(MIN_FONT_PX)로도 상자가 사진 안에 들어가지 않으면 사진을 줄이거나 번호를 자르지 않고
    아래쪽에 번호 띠를 덧붙인다 → 허용되는 모든 크기에서 번호 전체가 출력 안에 있다 (R4-F8).
    """
    font = ImageFont.load_default(size=max(MIN_FONT_PX, max(w, h) // 40))
    left, top, right, bottom = font.getbbox(label)
    pad = max(4, (bottom - top) // 3)
    box_w, box_h = right - left + 2 * pad, bottom - top + 2 * pad
    if box_w + 2 * pad <= w and box_h + 2 * pad <= h:
        canvas, x0, y0 = (w, h), w - box_w - pad, h - box_h - pad  # 우하단 (상세설계 §6)
    else:
        cw = max(w, box_w)
        canvas, x0, y0 = (cw, h + box_h), cw - box_w, h
    return canvas, (x0, y0, x0 + box_w, y0 + box_h), (x0 + pad - left, y0 + pad - top), font


def render(jpeg: bytes, token: bytes, size: Literal["thumb", "full"]) -> bytes:
    """저장된 공통본에 수령자 배포번호를 픽셀로 새겨 새 JPEG를 만든다."""
    label = format_token(token)
    try:
        with Image.open(io.BytesIO(jpeg), formats=["JPEG"]) as src:
            # 정규화된 저장본만 다룬다. 크기 이상은 디코딩 전에 거부 (자원 고갈 방지)
            if max(src.size) > STORED_LONG_SIDE:
                raise MarkingError("unexpected size")
            img = src.convert("RGB")
    except (OSError, Image.DecompressionBombError) as exc:
        raise MarkingError("decode failed") from exc
    img.info = {}  # 입력의 ICC·EXIF 등을 출력으로 넘기지 않는다
    if size == "thumb":
        img.thumbnail((THUMB_LONG_SIDE, THUMB_LONG_SIDE))

    (cw, ch), (x0, y0, x1, y1), origin, font = _layout(*img.size, label)
    if (cw, ch) != img.size:
        canvas = Image.new("RGB", (cw, ch), (0, 0, 0))
        canvas.paste(img, (0, 0))
        img = canvas
    draw = ImageDraw.Draw(img)
    # 대비되는 배경 상자 위에 번호를 새긴다 (CSS 덧씌우기 아님, 기획서 2.3)
    draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=(0, 0, 0))
    draw.text(origin, label, font=font, fill=(255, 255, 255))

    out = io.BytesIO()
    img.save(out, "JPEG", quality=JPEG_QUALITY)
    data = out.getvalue()
    assert_no_metadata(data)
    return data
