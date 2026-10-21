# 배포 러너: GitHub Actions self-hosted runner를 db2(standby)에 둔다. 밖에서 들어오는 길 없이(아웃바운드만) 작업을 받아
# release.sh를 노드별로 실행한다. 필요한 권한 두 가지만 연다 — db2 → 각 노드 22, standby 동적 그룹 → 이 LB의 backend 갱신(use).
locals { runner_ip = local.nodes["db2"].ip }
resource "oci_core_network_security_group_security_rule" "runner_ssh" {
  for_each                  = toset(["app", "data"])
  network_security_group_id = oci_core_network_security_group.main[each.key].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source                    = "${local.runner_ip}/32"
  description               = "deploy runner (db2) → ssh"
  tcp_options {
    destination_port_range {
      min = 22
      max = 22
    }
  }
}
# NSG는 상태 추적이라 응답은 자동이지만, db2가 먼저 여는 연결에는 data NSG의 egress 22 허용이 필요하다
resource "oci_core_network_security_group_security_rule" "runner_ssh_out" {
  network_security_group_id = oci_core_network_security_group.main["data"].id
  direction                 = "EGRESS"
  protocol                  = "6"
  destination               = oci_core_vcn.main.cidr_blocks[0]
  description               = "deploy runner (db2) → nodes ssh"
  tcp_options {
    destination_port_range {
      min = 22
      max = 22
    }
  }
}
resource "oci_identity_policy" "runner_lb" {
  provider       = oci.home
  compartment_id = var.compartment_ocid
  name           = "${var.name}-runner-lb"
  # use = inspect·read + UPDATE(backend drain/재투입·헬스 조회). 생성·삭제 없음. 이 컴파트먼트의 LB는 이 스택의 1개뿐이라
  # LB 단위 where 조건은 두지 않는다 (조건 변수 지원이 불확실해 NotAuthorized가 났다).
  description = "Deploy runner on standby drains/re-adds LB backends"
  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.node["standby"].name} to use load-balancers in compartment id ${var.compartment_ocid}",
  ]
}
