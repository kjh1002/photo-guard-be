**2026-10-18 확인 기준, “그대로 apply하면 무조건 월 0원”이라는 판정은 불가합니다. PAYG라면 조건부 0원이 가능하지만, PAYG 미전환 계정은 현재 A1 무료 한도를 이미 기존 VM만으로 사용하고 있습니다.**

현재 [Always Free 문서](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)는 A1 **월 1,500 OCPU·시간 / 9,000 GB·시간**, 미전환 계정 기준 **2 OCPU/12 GB**를 명시합니다. 반면 [공식 가격표](https://www.oracle.com/cloud/price-list/)는 **유료 테넌시 월 3,000 OCPU·시간 / 18,000 GB·시간**을 명시합니다. 따라서 저장소의 “모든 테넌시 4/24 무료” 설명은 현재 조건을 정확히 반영하지 못합니다.

| 자원 | Always Free 포함 여부 | 무료 한도 | 이 구성의 사용량 — 기존 포함 | 판정 |
|---|---|---|---|---|
| A1 OCPU·메모리 | 포함, 계정 유형별 차이 | 미전환: 1,500 OCPU·h / 9,000 GB·h. PAYG: 3,000 / 18,000, 매월 | **3대, 4 OCPU/24 GB**. 31일 연속 실행: **2,976 OCPU·h / 17,856 GB·h** | **PAYG: 0원 범위. 미전환: 한도 초과·생성 제한, 확인 필요** |
| 부트·블록 볼륨 | 포함 | 홈 리전 합계 **200 GB**. 50 GB 기준 4개 분량 | 부트 **3개, 145 GB**. 별도 블록 0개 | **0원**, 다른 잔존 볼륨 없다는 조건 |
| 볼륨 백업 | 포함 | 부트·블록 합계 **5개** | 신규 0개, 기존 백업 수 미제공 | **확인 필요** |
| Flexible LB | 포함 | **1개**, 최소·최대 모두 **10 Mbps**. 2020-12-15 이후 생성 테넌시 기준 | 1개, min=max=10 | **0원**, 기존 LB가 무료 몫을 쓰지 않는 조건 |
| VCN·Subnet·IGW·NSG | 기본 네트워크 무료 | 미전환 VCN 2개. 나머지는 서비스 생성 한도 별도 | 신규 VCN 1, Subnet 3, IGW 1, NSG 3. 기존 네트워크 수 미제공 | **0원**, 생성 한도 확인 |
| NAT Gateway | 무료 제공량·계정별 생성 가능 여부 확인 필요 | 일반 한도 VCN당 1개. 미전환 계정 허용량은 콘솔 확인 | 신규 1개 | **확인 필요** |
| Service Gateway | 서비스 자체 무료 | VCN당 1개 | 신규 1개 | **0원**, 계정의 생성 가능 여부 확인 |
| 인터넷 아웃바운드 | 포함 | **월 10 TB** | 기존 VM + LB + NAT 경유 전송 합계 미정 | **과금 가능**, PAYG에서 무료량 초과 시 |
| 임시 공인 IPv4 | 주소 자체 무료 | 생성·할당 한도 별도 | 신규 LB·NAT 각 1개, 신규 VM 0개. 기존 VM IP 유형 미확인 | **0원**, 주소 요금 기준 |
| 예약 공인 IPv4 | 주소 자체 무료, 미연결 예약도 무료 | 생성 한도 별도 | 명시적 신규 예약 0개. 기존 예약 여부 미확인 | **0원**, 주소 요금 기준 |
| Vault `DEFAULT` | 포함 | 가상 프라이빗 Vault는 제외 | `DEFAULT` 1개 | **0원** |
| AES 키·키 버전 | 포함 | **SOFTWARE는 모든 버전 무료**. HSM은 합계 20버전 무료 | **SOFTWARE AES-256 키 1개**, 최초 1버전 | **0원** |
| Secret | 포함 | 150개. Secret당 버전 40개: 활성 계열 20 + 삭제 대기 20 | `api`, `primary` **2개**, 최초 각 1버전 | **0원** |
| Dynamic group·Policy | 기본 IAM 기능 | 서비스 생성 한도 별도 | Dynamic group **2개**, Policy **1개** | **0원** |
| Bastion `STANDARD` | 무료·유료 계정 모두 무료 | 서비스 생성 한도 별도 | 1개 | **0원** |
| Logging | 무료 구간 있음 | **월 로그 저장량 첫 10 GB**. 수집·검색 자체 무료 | LB 오류 로그 1개, 보존 30일. 실제 저장량 미정 | **과금 가능** |
| Monitoring | 무료 구간 있음 | 월 사용자 지표 수집 **5억**, 조회 **10억** 데이터 포인트. OCI 기본 지표 수집은 별도 무료 | 신규 VM 2대 모니터링 활성. 알람 **0개**. 기존 포함 조회량 미정 | **기본 수집 0원**, 조회 초과 시 과금 가능 |
| Object Storage·Queue·Email | 미사용 | 이번 판정에 적용 없음 | 모두 신규 0개 | **0원** |

볼륨·LB·Secret 한도 근거는 [Always Free 문서](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)입니다. **볼륨 4개는 50 GB 기준의 용량 계산**이며, 별도의 고정 개수 제한과 혼동하면 안 됩니다. 기존 **45 GB가 OS에서 보이는 크기라면**, 콘솔의 실제 프로비저닝 용량으로 다시 계산해야 합니다.

네트워크 근거: [VCN·Service Gateway FAQ](https://www.oracle.com/cloud/networking/virtual-cloud-network/faq/), [전송 요금](https://www.oracle.com/cloud/networking/virtual-cloud-network/pricing/), [공인 IP 무료 안내](https://blogs.oracle.com/developers/setting-up-a-virtual-cloud-network-vcn-in-oracle-cloud-infrastructure), [서비스 생성 한도](https://docs.oracle.com/en-us/iaas/Content/General/service-limits/default.htm). **NAT 자체의 시간·처리량 요금을 명시한 최신 공식 근거는 이번 확인에서 확보하지 못했으므로 확인 필요로 남깁니다.** 생성 한도와 무료 여부는 별개입니다.

운영 서비스 근거: [키·Secret·Bastion·Logging·Monitoring 가격표](https://www.oracle.com/cloud/price-list/), [Logging 수집·검색 무료 안내](https://www.oracle.com/application-development/logging/), [Monitoring 과금 기준](https://www.oracle.com/cloud/cloud-native/monitoring/faq/). **로그 보존 30일은 저장량 제한이 아니며, 알람 0개도 Monitoring 사용량 0을 뜻하지 않습니다.**

| 시점·변경 | 비용·유지 판정 |
|---|---|
| Free Trial 종료 | **30일 또는 US$300 크레딧 소진 중 먼저 도달하는 때** 종료. Always Free 적격 자원은 이후에도 기간 제한 없이 무료 사용 가능 |
| 미전환 상태에서 Trial 종료 시 A1 초과 | 초과분만 남겨 두고 무료 운영하는 구조가 아님. 공식 FAQ는 **기존 A1 전체 비활성화 및 30일 후 삭제 가능**을 명시 |
| 미전환 계정의 유휴 A1 | **7일 동안** CPU 사용률의 **95백분위 <20%**, 네트워크 사용률 **<20%**, 메모리 사용률 **<20%**를 모두 만족하면 회수 대상. 정확한 회수 실행일은 보장되지 않음 |
| PAYG 전환 | 무료 구간은 유지. 서비스별 무료량을 넘는 사용량에 정상 요금 적용. 전환 자체에 최소 사용료·선납 의무 없음 |
| `demo` → `ha` | 기존 포함 **5대, 6 OCPU/36 GB, 부트 245 GB**. 31일 실행 시 **4,464 OCPU·h / 26,784 GB·h**로 PAYG 무료량도 초과 |
| 볼륨 추가·보존 | 현재 계산에서 50 GB 하나 추가하면 **195 GB**, 두 개 추가하면 **245 GB**. `preserve_boot_volume=true`이므로 남겨진 볼륨도 합산 |
| LB 추가·대역폭 변경 | 두 번째 LB 또는 min/max 10 Mbps 조건 이탈 시 무료 대상에서 벗어날 수 있음 |
| 로그·트래픽 증가 | 로그 저장량 월 10 GB, 인터넷 송신 월 10 TB 초과 시 PAYG 과금 가능 |
| Vault 변경·회전 | 가상 프라이빗 Vault는 유료. HSM으로 바꾸면 20버전 초과가 비용 요인. 현재 SOFTWARE 키 회전은 그 HSM 한도를 소비하지 않음 |
| Secret·알람 증가 | Secret 수·버전 제한 초과를 곧바로 과금으로 단정할 수 없음. 생성 제한 확인 필요. 알람 활성화 시 지표 조회·Notifications 사용량도 확인 |

Trial·전환·A1 초과 처리 근거는 [Free Tier FAQ](https://www.oracle.com/cloud/free/faq/), 유휴 회수 조건은 [Always Free 정책](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)입니다. PAYG 전환으로 유휴 회수가 무조건 면제된다고는 이번 근거만으로 단정하지 않습니다.

파일상 주의점은 두 가지입니다. [README](~/dev/photo-guard-be/infra/oci/README.md:9)와 [이전 계획](~/dev/photo-guard-be/docs/개발/06_OCI_이전계획.md:23)의 4/24 무료 설명에는 계정 구분이 빠져 있습니다. 또한 [terraform.tfvars.example](~/dev/photo-guard-be/infra/oci/terraform.tfvars.example)에 `topology`가 없고 [기본값은 `ha`](~/dev/photo-guard-be/infra/oci/variables.tf:53)이므로, 실제 tfvars의 **`topology = "demo"` 명시가 필수**입니다.

**최종 판정:** PAYG이며 다른 자원이 무료 몫을 소비하지 않고 로그·전송·조회량이 한도 이내라면 이 `demo` 구성은 월 0원이 가능합니다. 미전환 계정은 기존 VM 유지 전제에서 현재 A1 한도를 넘으므로 그대로 무료 증설할 수 있다고 보면 안 됩니다. apply 전 콘솔에서 **계정 유형·Trial 잔액, 홈 리전 `ap-osaka-1`, A1 무료 적용량과 생성 한도, 실제 부트 용량·잔존 볼륨·기존 LB, NAT/Service Gateway 허용량, 오사카 A1 재고**를 반드시 확인해야 합니다. 콘솔의 실제 사용량·계약 요율과 재고는 확인하지 않았으며, 파일 수정이나 apply는 수행하지 않았습니다.