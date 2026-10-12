"""사진·객체 삭제 수명주기 (상세설계 §11). photo-service의 삭제·재게시와 cli.py 정리 작업이 공유한다.

순서: 학급 잠금 아래에서 사진 `deleting`·하위 행 삭제·객체 `deleting` → 커밋 → 파일(최종·`.tmp`) 삭제 → 부재 확인 후
객체·사진 행 삭제. 어느 단계에서 실패해도 `deleting` 행이 남아 `cli.py sweep`이 다시 시도한다.
`tx`는 새 트랜잭션 컨텍스트를 여는 함수다(서비스: `transaction(p)`, CLI: 학급 잠금·RLS 컨텍스트를 설정한 svc_cli 세션).
"""

import logging
import uuid
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager

from sqlalchemy import delete, exists, select, update
from sqlalchemy.orm import Session

from app.core.db import lock_class
from app.core.storage import object_store
from app.models import DistToken, Photo, PhotoVersion, Report, StoredObject, VersionChild

log = logging.getLogger("photoguard")
Tx = Callable[[], AbstractContextManager[Session]]


def mark_photo_deleting(db: Session, photo_id: uuid.UUID) -> list[uuid.UUID]:
    """lock_class 이후 호출. 사진을 종결 상태로 바꾸고 토큰·신고·스냅샷·버전 행을 지운다. 반환: 지울 객체 ID."""
    versions = db.execute(
        select(PhotoVersion.id, PhotoVersion.object_id).where(PhotoVersion.photo_id == photo_id)
    ).all()
    version_ids = [v.id for v in versions]
    object_ids = [v.object_id for v in versions]
    db.execute(
        update(Photo)
        .where(Photo.id == photo_id)
        .values(status="deleting", current_version_id=None, revision=Photo.revision + 1)
        .execution_options(synchronize_session=False)
    )
    db.execute(delete(DistToken.__table__).where(DistToken.photo_id == photo_id))
    db.execute(delete(Report.__table__).where(Report.photo_id == photo_id))
    db.execute(delete(VersionChild.__table__).where(VersionChild.version_id.in_(version_ids)))
    mark_objects_deleting(db, object_ids)
    db.execute(delete(PhotoVersion.__table__).where(PhotoVersion.photo_id == photo_id))
    return object_ids


def mark_objects_deleting(db: Session, object_ids: Iterable[uuid.UUID]) -> None:
    db.execute(
        update(StoredObject)
        .where(StoredObject.id.in_(list(object_ids)))
        .values(state="deleting")
        .execution_options(synchronize_session=False)
    )


def delete_files(object_ids: Iterable[uuid.UUID]) -> list[uuid.UUID]:
    """파일을 지우고 부재가 확인된 ID만 반환한다. 실패분은 deleting 행으로 남아 재시도된다."""
    store = object_store()
    gone = []
    for object_id in object_ids:
        try:
            store.delete(object_id)
        except OSError:
            log.warning("object delete failed")
            continue
        if not store.exists(object_id):
            gone.append(object_id)
    return gone


def delete_object_rows(db: Session, object_ids: Iterable[uuid.UUID]) -> None:
    """파일 부재가 확인된 deleting 객체 행 삭제. 아직 버전(발급 이력 보존용)이 참조하는 행은 남긴다."""
    db.execute(
        delete(StoredObject.__table__).where(
            StoredObject.id.in_(list(object_ids)),
            StoredObject.state == "deleting",
            ~exists().where(PhotoVersion.object_id == StoredObject.id),
        )
    )


def purge_objects(tx: Tx, object_ids: Iterable[uuid.UUID]) -> None:
    gone = delete_files(object_ids)
    if gone:
        with tx() as db:
            delete_object_rows(db, gone)


def finish_photo_delete(tx: Tx, class_id: uuid.UUID, photo_id: uuid.UUID, object_ids: list[uuid.UUID]) -> None:
    """mark_photo_deleting 커밋 이후: 파일 삭제 → 부재 확인 객체 행·사진 행 삭제."""
    gone = delete_files(object_ids)
    with tx() as db:
        lock_class(db, class_id)
        delete_object_rows(db, gone)
        db.execute(delete(Photo.__table__).where(Photo.id == photo_id, Photo.status == "deleting"))
