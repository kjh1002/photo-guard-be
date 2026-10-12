import secrets
import uuid

import pytest

from app.core.storage import ObjectStore, StorageError


def test_roundtrip_is_encrypted_and_tamper_evident(tmp_path):
    store = ObjectStore(str(tmp_path), secrets.token_bytes(32))
    oid = uuid.uuid4()
    store.put(oid, b"photo-bytes")
    raw = (tmp_path / oid.hex).read_bytes()
    assert b"photo-bytes" not in raw
    assert store.get(oid) == b"photo-bytes"
    (tmp_path / oid.hex).write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    with pytest.raises(StorageError):
        store.get(oid)


def test_object_bound_to_its_id(tmp_path):
    store = ObjectStore(str(tmp_path), secrets.token_bytes(32))
    a, b = uuid.uuid4(), uuid.uuid4()
    store.put(a, b"x")
    (tmp_path / b.hex).write_bytes((tmp_path / a.hex).read_bytes())  # 다른 ID로 바꿔치기
    with pytest.raises(StorageError):
        store.get(b)


def test_rejects_non_uuid_keys(tmp_path):
    store = ObjectStore(str(tmp_path), secrets.token_bytes(32))
    with pytest.raises(TypeError):
        store.put("../../etc/passwd", b"x")
