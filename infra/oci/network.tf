locals {
  tags = { project = var.name, managed_by = "terraform" }
  all_nodes = {
    backend1 = { role = "api", ip = "10.42.10.11", subnet = "app", fd = "FAULT-DOMAIN-1" }
    backend2 = { role = "api", ip = "10.42.10.12", subnet = "app", fd = "FAULT-DOMAIN-2" }
    db1      = { role = "primary", ip = "10.42.20.11", subnet = "data", fd = "FAULT-DOMAIN-1" }
    db2      = { role = "standby", ip = "10.42.20.12", subnet = "data", fd = "FAULT-DOMAIN-2" }
  }
  # 토폴로지별 노드와 [OCPU, GB]. free = 유료(PAYG) 테넌시의 A1 무료분(월 3,000 OCPU·h/18,000 GB·h = 상시 4/24) 안에서
  # backend 2대 + db1, 부트볼륨 150 GB (무료 200 GB 중 나머지는 데모 호스트 몫). ha 는 4/24 이지만 볼륨 200 GB 로 데모 호스트 자리가 없다.
  topologies = {
    ha   = { backend1 = [1, 6], backend2 = [1, 6], db1 = [1, 6], db2 = [1, 6] }
    free = { backend1 = [1, 6], backend2 = [1, 6], db1 = [2, 12] }
    demo = { backend1 = [2, 12], db1 = [2, 12] }
  }
  nodes = { for k, v in local.all_nodes : k => merge(v, { ocpus = local.topologies[var.topology][k][0], memory = local.topologies[var.topology][k][1] })
  if contains(keys(local.topologies[var.topology]), k) }
  roles = toset(distinct([for n in local.nodes : n.role]))
}
resource "oci_core_vcn" "main" {
  compartment_id = var.compartment_ocid
  cidr_blocks    = ["10.42.0.0/16"]
  display_name   = var.name
  dns_label      = "photoguard"
  freeform_tags  = local.tags
}
resource "oci_core_internet_gateway" "main" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  enabled        = true
  display_name   = "${var.name}-igw"
}
resource "oci_core_nat_gateway" "main" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name}-nat"
}
data "oci_core_services" "all" {
  filter {
    name   = "name"
    values = ["All .* Services In Oracle Services Network"]
    regex  = true
  }
}
resource "oci_core_service_gateway" "main" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  services { service_id = data.oci_core_services.all.services[0].id }
  display_name = "${var.name}-service"
}
resource "oci_core_route_table" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  route_rules {
    destination       = "0.0.0.0/0"
    network_entity_id = oci_core_internet_gateway.main.id
  }
}
resource "oci_core_route_table" "private" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  route_rules {
    destination       = "0.0.0.0/0"
    network_entity_id = oci_core_nat_gateway.main.id
  }
  route_rules {
    destination       = data.oci_core_services.all.services[0].cidr_block
    destination_type  = "SERVICE_CIDR_BLOCK"
    network_entity_id = oci_core_service_gateway.main.id
  }
}
# 빈 Security List로 OCI 기본 SSH/all-egress 규칙을 상속하지 않는다.
resource "oci_core_security_list" "empty" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name}-nsg-only"
}
resource "oci_core_subnet" "main" {
  for_each                   = { public = "10.42.0.0/24", app = "10.42.10.0/24", data = "10.42.20.0/24" }
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.main.id
  cidr_block                 = each.value
  display_name               = "${var.name}-${each.key}"
  dns_label                  = each.key
  prohibit_public_ip_on_vnic = each.key != "public"
  route_table_id             = each.key == "public" ? oci_core_route_table.public.id : oci_core_route_table.private.id
  security_list_ids          = each.key == "app" ? [oci_core_security_list.empty.id, oci_core_security_list.bastion.id] : [oci_core_security_list.empty.id]
}
resource "oci_core_network_security_group" "main" {
  for_each       = toset(["lb", "app", "data"])
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name}-${each.key}"
}
resource "oci_core_network_security_group_security_rule" "https" {
  for_each                  = toset(var.origin_ingress_cidrs)
  network_security_group_id = oci_core_network_security_group.main["lb"].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source                    = each.value
  tcp_options {
    destination_port_range {
      min = 443
      max = 443
    }
  }
}
locals {
  tcp_links = {
    lb_app     = { from = "lb", to = "app", port = 8080 }
    app_pg     = { from = "app", to = "data", port = 5432 }
    app_redis  = { from = "app", to = "data", port = 6379 }
    repl_pg    = { from = "data", to = "data", port = 5432 }
    repl_redis = { from = "data", to = "data", port = 6379 }
  }
}
resource "oci_core_network_security_group_security_rule" "internal_in" {
  for_each                  = local.tcp_links
  network_security_group_id = oci_core_network_security_group.main[each.value.to].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source_type               = "NETWORK_SECURITY_GROUP"
  source                    = oci_core_network_security_group.main[each.value.from].id
  tcp_options {
    destination_port_range {
      min = each.value.port
      max = each.value.port
    }
  }
}
resource "oci_core_network_security_group_security_rule" "internal_out" {
  for_each                  = local.tcp_links
  network_security_group_id = oci_core_network_security_group.main[each.value.from].id
  direction                 = "EGRESS"
  protocol                  = "6"
  destination_type          = "NETWORK_SECURITY_GROUP"
  destination               = oci_core_network_security_group.main[each.value.to].id
  tcp_options {
    destination_port_range {
      min = each.value.port
      max = each.value.port
    }
  }
}
# OS/컨테이너 다운로드와 HTTPS webhook. DB 포트의 인터넷 egress는 열지 않는다.
resource "oci_core_network_security_group_security_rule" "web_out" {
  for_each                  = { for p in setproduct(["app", "data"], [80, 443]) : "${p[0]}-${p[1]}" => p }
  network_security_group_id = oci_core_network_security_group.main[each.value[0]].id
  direction                 = "EGRESS"
  protocol                  = "6"
  destination               = "0.0.0.0/0"
  tcp_options {
    destination_port_range {
      min = each.value[1]
      max = each.value[1]
    }
  }
}
resource "oci_core_network_security_group_security_rule" "services_out" {
  for_each                  = toset(["app", "data"])
  network_security_group_id = oci_core_network_security_group.main[each.key].id
  direction                 = "EGRESS"
  protocol                  = "all"
  destination               = "169.254.0.0/16"
  description               = "OCI DNS, NTP, IMDS and instance identity"
}
resource "oci_bastion_bastion" "main" {
  bastion_type                 = "STANDARD"
  compartment_id               = var.compartment_ocid
  target_subnet_id             = oci_core_subnet.main["app"].id
  client_cidr_block_allow_list = var.admin_cidrs
  max_session_ttl_in_seconds   = 10800
  name                         = replace(var.name, "-", "")
}
# Bastion endpoint에는 NSG를 붙일 수 없으므로 해당 서브넷 SL에서 대상 SSH만 허용.
resource "oci_core_security_list" "bastion" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name}-bastion-egress"
  egress_security_rules {
    protocol    = "6"
    destination = "10.42.0.0/16"
    tcp_options {
      min = 22
      max = 22
    }
  }
}
resource "oci_core_network_security_group_security_rule" "ssh" {
  for_each                  = toset(["app", "data"])
  network_security_group_id = oci_core_network_security_group.main[each.key].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source                    = "${oci_bastion_bastion.main.private_endpoint_ip_address}/32"
  tcp_options {
    destination_port_range {
      min = 22
      max = 22
    }
  }
}
resource "oci_core_network_security_group_security_rule" "path_mtu" {
  for_each                  = toset(["lb", "app", "data"])
  network_security_group_id = oci_core_network_security_group.main[each.key].id
  direction                 = "INGRESS"
  protocol                  = "1"
  source                    = "0.0.0.0/0"
  description               = "Path MTU discovery (not application ingress)"
  icmp_options {
    type = 3
    code = 4
  }
}
