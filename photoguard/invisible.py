"""비가시 표식: 밝기 채널에 64비트 토큰을 DWT-DCT 계수 쌍 순서로 삽입·추출한다 (기획서 2.3·2.7, 외부API설계 §12).

Haar DWT LEVELS단의 LL 대역을 4×4 블록으로 나눠 블록마다 같은 주파수대 계수 두 개의 크기 순서로 비트 하나를 싣는다.
블록 (bx, by)는 원 슬롯 (bx + 8·by) mod 64 에 속하고, 어느 슬롯에 토큰의 몇 번째 비트가 (어느 극성으로) 들어가는지는
키(HMAC 유도 순열·마스크)로 정한다. 추출은 슬롯별 다수결이고, 잘라낸 사진은 격자 정렬(GRID×GRID가지)과 슬롯 위상(64가지)을 찾아 읽는다.
키가 없으면 블록 배치에서 토큰을 되읽거나 특정 토큰을 위조해 넣을 수 없다 (보안점검 2026-10-27: 키 없는 표식은 조사 단서로도 약함).
단, 운반 계수(PAIR)는 공개이므로 코드를 아는 공격자가 표식을 지우는 것까지 막지는 않는다 — 어떤 블라인드 표식도 같다.
numpy·stdlib(hmac) 외 의존성 없음.
"""

import hashlib
import hmac

import numpy as np

TOKEN_BYTES = 8
BITS = TOKEN_BYTES * 8
LEVELS = 2  # Haar 단수. 2단이면 블록 하나가 16×16픽셀을 덮어 축소·재압축 뒤에도 남는다
BLOCK = 4
PAIR = ((1, 2), (2, 1))  # 비트를 싣는 같은 주파수대의 계수 쌍
MARGIN = 16.0 * (2 ** (LEVELS - 1))  # 두 계수의 크기 차이 목표 (LL 계수는 단마다 2배). 16이면 50% 축소+JPEG70에서도 읽히고 화질 손실이 작다
EMBED_MIN = MARGIN * 2  # 최대 AC 계수가 이보다 작은 매끈한 블록(피부·벽·옷)에는 넣지 않는다 — 질감이 있는 곳에만 숨긴다
DECODE_MIN = MARGIN  # 추출 때 이보다 작은 블록은 표를 세지 않는다
GRID = BLOCK * (2 ** LEVELS)  # 픽셀 단위 격자 간격
MIN_SIDE = GRID * 8  # 이보다 작은 변은 블록이 너무 적어 삽입하지 않는다

_k = np.arange(BLOCK, dtype=np.float64)
_DCT = np.sqrt(2.0 / BLOCK) * np.cos(np.pi * (2 * _k[None, :] + 1) * _k[:, None] / (2 * BLOCK))
_DCT[0] /= np.sqrt(2.0)


def _haar(y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    a, b = y[0::2, 0::2], y[0::2, 1::2]
    c, d = y[1::2, 0::2], y[1::2, 1::2]
    return (a + b + c + d) / 2, (a - b + c - d) / 2, (a + b - c - d) / 2, (a - b - c + d) / 2


def _ihaar(ll, lh, hl, hh) -> np.ndarray:
    out = np.empty((ll.shape[0] * 2, ll.shape[1] * 2), dtype=np.float64)
    out[0::2, 0::2] = (ll + lh + hl + hh) / 2
    out[0::2, 1::2] = (ll - lh + hl - hh) / 2
    out[1::2, 0::2] = (ll + lh - hl - hh) / 2
    out[1::2, 1::2] = (ll - lh - hl + hh) / 2
    return out


def _analyze(y: np.ndarray) -> tuple[np.ndarray, list]:
    """LEVELS단 Haar: (최저 LL, [(lh, hl, hh), …])."""
    ll, details = y, []
    for _ in range(LEVELS):
        ll, lh, hl, hh = _haar(ll)
        details.append((lh, hl, hh))
    return ll, details


def _synthesize(ll: np.ndarray, details: list) -> np.ndarray:
    for lh, hl, hh in reversed(details):
        ll = _ihaar(ll, lh, hl, hh)
    return ll


def _blocks(ll: np.ndarray) -> np.ndarray:
    """(n, 4, 4) 블록 배열. ll은 변이 4의 배수여야 한다."""
    h, w = ll.shape
    return ll.reshape(h // BLOCK, BLOCK, w // BLOCK, BLOCK).swapaxes(1, 2).reshape(-1, BLOCK, BLOCK)


def _unblocks(blocks: np.ndarray, h: int, w: int) -> np.ndarray:
    return blocks.reshape(h // BLOCK, w // BLOCK, BLOCK, BLOCK).swapaxes(1, 2).reshape(h, w)


def _activity(coeffs: np.ndarray) -> np.ndarray:
    """블록마다 DC를 뺀 절댓값 최대 계수: 질감 세기."""
    flat = np.abs(coeffs.reshape(len(coeffs), -1)).copy()
    flat[:, 0] = 0.0
    return flat.max(axis=1)


def _slots(bh: int, bw: int) -> np.ndarray:
    by, bx = np.divmod(np.arange(bh * bw), bw)
    return (bx + 8 * by) % BITS


def _token_bits(token: bytes) -> np.ndarray:
    if len(token) != TOKEN_BYTES:
        raise ValueError("token must be 8 bytes")
    return np.unpackbits(np.frombuffer(token, dtype=np.uint8))


def _keyed(key: bytes) -> tuple[np.ndarray, np.ndarray]:
    """키 → (비트 i가 들어가는 원 슬롯 perm[i], 극성 마스크 64비트). HMAC-SHA256 카운터 모드로 유도하므로 numpy 난수 생성기의
    버전별 수열 차이에 영향받지 않는다. 키는 SECRETS_KEY에서 유도한 32바이트 (app.core.config.Settings.invisible_key)."""
    if len(key) < 16:
        raise ValueError("key must be at least 16 bytes")  # 빈 키·짧은 키로 조용히 동작하지 않는다
    stream = b"".join(hmac.new(key, b"photoguard-invisible-v1/" + bytes([i]), hashlib.sha256).digest() for i in range(5))
    perm = np.argsort(np.frombuffer(stream[:128], dtype=">u2"), kind="stable")
    mask = np.unpackbits(np.frombuffer(stream[128:136], dtype=np.uint8))
    return perm, mask


def embed(y: np.ndarray, token: bytes, key: bytes) -> np.ndarray:
    """밝기 배열(H×W, 0~255)에 토큰을 넣은 새 배열. 크기가 작으면 원본 복사본을 돌려준다.

    비트는 같은 주파수대의 두 계수 c1=(1,2), c2=(2,1)의 크기 순서로 싣는다(1: |c1| ≥ |c2|+M, 0: 반대).
    순서는 축소·재압축으로 계수가 함께 작아져도 유지되므로 절대 크기 양자화보다 잘 살아남는다.
    키는 비트의 슬롯 배치·극성만 정하고 계수를 벌리는 양(MARGIN)과 대상 블록(EMBED_MIN)은 그대로이므로 화질 영향은 키와 무관하다."""
    perm, mask = _keyed(key)
    bits = np.empty(BITS, dtype=np.float64)
    bits[perm] = _token_bits(token) ^ mask  # 원 슬롯 perm[i] 에 i번째 비트(마스크 적용)
    y = np.asarray(y, dtype=np.float64)
    h, w = (y.shape[0] // GRID) * GRID, (y.shape[1] // GRID) * GRID
    if h < MIN_SIDE or w < MIN_SIDE:
        return y.copy()
    ll, details = _analyze(y[:h, :w])
    coeffs = _DCT @ _blocks(ll) @ _DCT.T
    rows = np.flatnonzero(_activity(coeffs) >= EMBED_MIN)
    bit = bits[_slots(ll.shape[0] // BLOCK, ll.shape[1] // BLOCK)[rows]]
    c1, c2 = coeffs[rows, *PAIR[0]], coeffs[rows, *PAIR[1]]
    a1, a2 = np.abs(c1), np.abs(c2)
    want = np.where(bit == 1, a1 - a2, a2 - a1)  # 양수면 이미 맞는 순서
    short = np.clip(MARGIN - want, 0.0, None) / 2  # 부족한 만큼 둘을 반씩 벌린다
    hi_is_c1 = bit == 1
    n1 = np.where(hi_is_c1, a1 + short, np.clip(a1 - short, 0.0, None))
    n2 = np.where(hi_is_c1, np.clip(a2 - short, 0.0, None), a2 + short)
    coeffs[rows, *PAIR[0]] = np.where(c1 < 0, -n1, n1)
    coeffs[rows, *PAIR[1]] = np.where(c2 < 0, -n2, n2)
    ll2 = _unblocks(_DCT.T @ coeffs @ _DCT, ll.shape[0], ll.shape[1])
    out = y.copy()
    out[:h, :w] = _synthesize(ll2, details)
    return np.clip(out, 0.0, 255.0)


def _shares(y: np.ndarray) -> np.ndarray | None:
    """슬롯별 '1' 비율 64개 (표 무게 = 두 계수 차이, MARGIN에서 포화). 변이 너무 짧으면 None."""
    h, w = (y.shape[0] // GRID) * GRID, (y.shape[1] // GRID) * GRID
    if h < MIN_SIDE or w < MIN_SIDE:
        return None
    ll = _analyze(y[:h, :w])[0]
    coeffs = _DCT @ _blocks(ll) @ _DCT.T
    active = _activity(coeffs) >= DECODE_MIN
    diff = np.abs(coeffs[:, *PAIR[0]]) - np.abs(coeffs[:, *PAIR[1]])
    weight = np.clip(np.abs(diff) / MARGIN, 0.0, 1.0) * active
    slot = _slots(ll.shape[0] // BLOCK, ll.shape[1] // BLOCK)
    ones = np.bincount(slot, weights=weight * (diff > 0), minlength=BITS)
    total = np.bincount(slot, weights=weight, minlength=BITS)
    return np.where(total > 0, ones / np.maximum(total, 1e-9), 0.5)


def _decide(share: np.ndarray, keyed: tuple[np.ndarray, np.ndarray]) -> tuple[bytes, float]:
    """원 슬롯별 '1' 비율 → 키로 비트 순서·극성을 되돌린 토큰. 일치율은 슬롯 대칭이라 키와 무관하다."""
    perm, mask = keyed
    bits = (share[perm] > 0.5).astype(np.uint8) ^ mask
    agreement = float(np.mean(np.maximum(share, 1.0 - share)))
    return np.packbits(bits).tobytes(), agreement


def extract(y: np.ndarray, key: bytes) -> tuple[bytes, float]:
    """밝기 배열에서 토큰과 비트별 다수결 일치율(0.5=무작위, 1.0=완전 일치)을 읽는다. 격자가 원본과 같다고 본다."""
    keyed = _keyed(key)
    share = _shares(np.asarray(y, dtype=np.float64))
    if share is None:
        return bytes(TOKEN_BYTES), 0.0
    return _decide(share, keyed)


def extract_search(y: np.ndarray, key: bytes) -> tuple[list[bytes], float]:
    """잘라낸 사진용: 격자 정렬 GRID×GRID가지 중 일치율이 가장 높은 것을 고르고, 슬롯 위상 64가지의 토큰 후보를 모두 돌려준다.
    (위상이 달라도 일치율은 같으므로 어느 후보가 맞는지는 원장과 대조해야 한다.) 반복 횟수는 고정."""
    keyed = _keyed(key)
    y = np.asarray(y, dtype=np.float64)
    best_share, best_agreement = None, 0.0
    for oy in range(GRID):
        for ox in range(GRID):
            share = _shares(y[oy:, ox:])
            if share is None:
                continue
            agreement = float(np.mean(np.maximum(share, 1.0 - share)))
            if agreement > best_agreement:
                best_share, best_agreement = share, agreement
    if best_share is None:
        return [], 0.0
    return [_decide(np.roll(best_share, phase), keyed)[0] for phase in range(BITS)], best_agreement
