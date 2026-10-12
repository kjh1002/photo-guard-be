"""동의 판정 규칙 (상세설계 §4·§5). 프레임워크·DB 비의존 — 호스트 서비스가 그대로 재사용한다."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Hashable


def effective_consent(verified_links: Iterable[Hashable], grants: Mapping[Hashable, bool]) -> bool:
    """확인된 보호자가 1명 이상이고 그 전원이 동의했을 때만 유효 (철회 우선)."""
    links = list(verified_links)
    return bool(links) and all(grants.get(link, False) for link in links)


@dataclass(frozen=True)
class ChildConsent:
    effective: bool
    version: int


def exposure_allowed(snapshot: Mapping[Hashable, int], current: Mapping[Hashable, ChildConsent]) -> bool:
    """사진 버전의 노출 아동 전원이 지금도 유효 동의 상태이고, 동의 버전이 게시 시점 스냅샷과 같아야 한다.

    동의를 끄고 다시 켜면 버전이 바뀌므로 차단됐던 옛 버전은 되살아나지 않는다 (I2).
    """
    for child, version in snapshot.items():
        state = current.get(child)
        if state is None or not state.effective or state.version != version:
            return False
    return True
