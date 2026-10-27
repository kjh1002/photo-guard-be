# 보안점검 2026-10-27 — Cloudflare security-audit-skill

[cloudflare/security-audit-skill](https://github.com/cloudflare/security-audit-skill)의 6단계 전체 감사(standard 프로필)를 photo-guard-be와 photo-guard-fe에 적용한 결과입니다.

| 레포 | 커밋 | 확정 | 확인 필요 | 보고서 |
|---|---|---|---|---|
| photo-guard-be | `3026e11` | medium 1, low 1 | 4 | [photo-guard-be/REPORT.md](photo-guard-be/REPORT.md) |
| photo-guard-fe | `2d56576` | 0 | 2 | [photo-guard-fe/REPORT.md](photo-guard-fe/REPORT.md) |

## 확정 취약점 (be)

- **medium**: 업로드 슬롯 4개를 모든 파트너가 함께 써서, 한 파트너가 슬롯을 점유하면 다른 테넌트의 complete가 차단됩니다. `app/core/upload.py:27`
- **low**: 비가시 워터마크에 키가 없어 추적 토큰을 다른 사진에 옮기거나 지울 수 있습니다. `photoguard/invisible.py`

## 레포별 파일

- `REPORT.md`: 요약, 확정 취약점과 확인 필요 단서, 하드닝 메모, 커버리지
- `FINDINGS-DETAIL.md`: 확정된 medium 이상 취약점의 재현 절차와 수정안
- `NEEDS-VALIDATION.md`: 확인 필요 단서의 소스 추적, 막힌 사실, 소유자가 확인할 항목
- `findings.json`, `coverage-ledger.json`: skill 스키마를 따르는 구조화된 결과. `validate-findings.cjs`와 `validate-coverage-ledger.cjs` 검증을 통과했습니다.
- `agents/*/artifacts/check-*.txt`: 샌드박스에서 재현한 기록

## 실행 조건

- **분석 방식**: 소스 검토와 Docker 샌드박스 안의 로컬 실행만 했습니다. 배포 환경에는 접속하지 않았습니다.
- **샌드박스 구성**: 네트워크는 차단하고 루프백만 허용했습니다. 대상 코드는 읽기 전용으로 두고, 비밀값은 실행할 때마다 새로 만든 더미 값을 썼습니다.
- **산출물 처리**: 재현 기록에 남은 더미 비밀값은 `<redacted-dummy>`로 바꿨습니다.
- **경로 표기**: `run-metadata.json` 등에 있는 경로는 감사를 실행한 로컬 PC 기준입니다.
