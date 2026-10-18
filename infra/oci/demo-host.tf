# 제휴사 데모(가상 알림장) 호스트 — 선택. Always Free AMD VM.Standard.E2.1.Micro(1/8 OCPU·1 GB, 부트 ~47 GB) 1대를 public subnet에 둔다.
# 이야기상 "다른 회사 서버"라 게이트웨이 NSG·Vault·Bastion과 공유하지 않는다: 공인 IP, 80/443 공개, 22는 키 인증(GitHub Actions 러너는 고정 IP가 없어 0.0.0.0/0).
# 배포는 photo-guard-demo-host 레포 CI(rsync + compose)가 지금처럼 수행한다. 앱 데이터(SQLite·사진)는 데모용이라 볼륨 보존·삭제 보호를 걸지 않는다.
variable "enable_demo_host" {
  description = "가상 알림장용 E2.1.Micro 1대 생성"
  type        = bool
  default     = false
}
variable "demo_image_ocid" {
  description = "데모 호스트 이미지(x86 Ubuntu 24.04). null이면 최신 Canonical 이미지"
  type        = string
  default     = null
}
data "oci_core_images" "ubuntu_amd" {
  count                    = var.enable_demo_host && var.demo_image_ocid == null ? 1 : 0
  compartment_id           = var.compartment_ocid
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = "VM.Standard.E2.1.Micro"
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}
resource "oci_core_network_security_group" "demo" {
  count          = var.enable_demo_host ? 1 : 0
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name}-demo"
}
resource "oci_core_network_security_group_security_rule" "demo_in" {
  for_each                  = var.enable_demo_host ? toset(["22", "80", "443"]) : toset([])
  network_security_group_id = oci_core_network_security_group.demo[0].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source                    = "0.0.0.0/0"
  tcp_options {
    destination_port_range {
      min = tonumber(each.value)
      max = tonumber(each.value)
    }
  }
}
resource "oci_core_network_security_group_security_rule" "demo_out" {
  count                     = var.enable_demo_host ? 1 : 0
  network_security_group_id = oci_core_network_security_group.demo[0].id
  direction                 = "EGRESS"
  protocol                  = "all"
  destination               = "0.0.0.0/0"
  description               = "apt, Docker Hub, Let's Encrypt, 게이트웨이 API 호출"
}
resource "oci_core_instance" "demo_host" {
  count               = var.enable_demo_host ? 1 : 0
  compartment_id      = var.compartment_ocid
  availability_domain = coalesce(var.availability_domain, data.oci_identity_availability_domains.main.availability_domains[0].name)
  display_name        = "${var.name}-demo-host"
  shape               = "VM.Standard.E2.1.Micro"
  source_details {
    source_type = "image"
    source_id   = var.demo_image_ocid != null ? var.demo_image_ocid : data.oci_core_images.ubuntu_amd[0].images[0].id
  }
  create_vnic_details {
    subnet_id        = oci_core_subnet.main["public"].id
    assign_public_ip = true
    hostname_label   = "demo"
    nsg_ids          = [oci_core_network_security_group.demo[0].id]
  }
  instance_options { are_legacy_imds_endpoints_disabled = true }
  metadata = {
    ssh_authorized_keys = trimspace(file(pathexpand(var.ssh_public_key_path)))
    user_data = base64encode("#cloud-config\n${yamlencode({
      package_update = true
      packages       = ["docker.io", "docker-compose-v2", "rsync"]
      runcmd = [["systemctl", "enable", "--now", "docker"], ["usermod", "-aG", "docker", "ubuntu"],
      ["install", "-d", "-o", "ubuntu", "-g", "ubuntu", "-m", "750", "/opt/photoguard", "/opt/photoguard/demo"]]
    })}")
  }
  freeform_tags = merge(local.tags, { role = "demo-host" })
  lifecycle { ignore_changes = [source_details[0].source_id] }
}
output "demo_host_ip" { value = try(oci_core_instance.demo_host[0].public_ip, null) }
