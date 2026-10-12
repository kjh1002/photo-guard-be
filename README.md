# 우리반 사진지킴이 — Backend

알림장·학급 사진 속 아이 보호 필터. 2026 제13회 SW 개발보안 경진대회 트랙 A 출품작 (퍼플팀).

- Frontend: [photo-guard-fe](https://github.com/newsbigdata-adient/photo-guard-fe)

## 스택
Java 21 · Spring Boot 4 · Spring Security · JPA · Flyway · PostgreSQL · Redis

## 실행
Docker가 켜져 있어야 합니다. `bootRun`이 `compose.yaml`(PostgreSQL·Redis)을 자동으로 띄웁니다.

```bash
./gradlew bootRun   # http://localhost:8080
./gradlew test
```

## 문서
- **[대회 평가기준·49개 보안약점 체크리스트](docs/평가기준.md)**
- [기획 정리](docs/기획/아이보호필터_기획정리.md)
- [개발기획서](docs/기획/개발기획서.md) · [템플릿 형식](docs/기획/개발기획서_템플릿형식.md) · [제출본 PDF](docs/기획/퍼플팀_개발기획서.PDF)
- [발표 Q&A 메모](docs/기획/발표_QA_메모.md)
- 공식 참고 문서 (개발보안·보안약점 진단·시큐어코딩·SW 공급망 보안): [docs/참고](docs/참고)
- 시스템 구성도: [PNG](docs/구성도/시스템_아키텍처.png) · [SVG](docs/구성도/시스템_아키텍처.svg) — `cd docs/구성도 && python3 build_arch.py`로 재생성

![시스템 구성도](docs/구성도/시스템_아키텍처.png)
