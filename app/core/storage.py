"""암호화 객체 저장소 (상세설계 §11). S3(SSE-KMS)의 로컬 대체이며 동등성을 주장하지 않는다.

- 경로는 서버가 만든 UUID에서만 계산한다. 사용자 입력 문자열을 경로로 받는 API가 없다
  (시큐어코딩가이드 입력데이터검증-경로 조작 및 자원 삽입).
- 형식: version(1) | nonce(12) | AES-256-GCM 암호문+태그. AAD = 객체 ID. 디스크에는 암호문만 기록한다.
- 인증 실패(InvalidTag)는 고정 오류로 끝내고 어떤 바이트도 반환하지 않는다.
"""

import os
import stat
import uuid
from functools import lru_cache
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import get_settings

_FORMAT_V1 = b"\x01"
_NONCE_LEN = 12


class StorageError(Exception):
    pass


class ObjectStore:
    def __init__(self, root: str, key: bytes):
        self._root = Path(root)
        self._aead = AESGCM(key)
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # 기존 디렉터리도 안전한지 확인: 심볼릭 링크 아님, 현재 사용자 소유, 그룹·기타 권한 없음 (R3)
        st = os.lstat(self._root)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise StorageError("unsafe storage directory")

    def _path(self, object_id: uuid.UUID) -> Path:
        if not isinstance(object_id, uuid.UUID):
            raise TypeError("object_id must be UUID")
        return self._root / object_id.hex

    def put(self, object_id: uuid.UUID, data: bytes) -> None:
        path = self._path(object_id)
        nonce = os.urandom(_NONCE_LEN)
        blob = _FORMAT_V1 + nonce + self._aead.encrypt(nonce, data, object_id.bytes)
        tmp = path.with_suffix(".tmp")
        # O_EXCL|O_NOFOLLOW: 기존 파일·심볼릭 링크를 따라가 덮어쓰지 않는다
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def get(self, object_id: uuid.UUID) -> bytes:
        try:
            fd = os.open(self._path(object_id), os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as exc:
            raise StorageError("unavailable") from exc
        with os.fdopen(fd, "rb") as f:
            blob = f.read()
        if len(blob) <= 1 + _NONCE_LEN or blob[:1] != _FORMAT_V1:
            raise StorageError("corrupt")
        nonce = blob[1 : 1 + _NONCE_LEN]
        try:
            return self._aead.decrypt(nonce, blob[1 + _NONCE_LEN :], object_id.bytes)
        except InvalidTag as exc:
            raise StorageError("corrupt") from exc

    def delete(self, object_id: uuid.UUID) -> None:
        self._path(object_id).unlink(missing_ok=True)

    def exists(self, object_id: uuid.UUID) -> bool:
        return self._path(object_id).exists()


@lru_cache
def object_store() -> ObjectStore:
    settings = get_settings()
    return ObjectStore(settings.storage_dir, settings.storage_key_bytes())
