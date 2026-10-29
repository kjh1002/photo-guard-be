data "oci_identity_availability_domains" "main" { compartment_id = var.tenancy_ocid }
data "oci_core_images" "ubuntu" {
  count                    = var.image_ocid == null ? 1 : 0
  compartment_id           = var.compartment_ocid
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = "VM.Standard.A1.Flex"
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}
resource "oci_core_instance" "node" {
  for_each            = local.nodes
  compartment_id      = var.compartment_ocid
  availability_domain = coalesce(var.availability_domain, data.oci_identity_availability_domains.main.availability_domains[0].name)
  display_name        = "${var.name}-${each.key}"
  fault_domain        = each.value.fd
  shape               = "VM.Standard.A1.Flex"
  shape_config {
    ocpus         = 1
    memory_in_gbs = 6
  }
  source_details {
    source_type             = "image"
    source_id               = var.image_ocid != null ? var.image_ocid : data.oci_core_images.ubuntu[0].images[0].id
    boot_volume_size_in_gbs = 50
  }
  preserve_boot_volume = true
  create_vnic_details {
    subnet_id        = oci_core_subnet.main[each.value.subnet].id
    assign_public_ip = false
    private_ip       = each.value.ip
    hostname_label   = each.key
    nsg_ids          = [oci_core_network_security_group.main[each.value.subnet].id]
  }
  agent_config {
    is_monitoring_disabled = false
    plugins_config {
      name          = "Compute Instance Monitoring"
      desired_state = "ENABLED"
    }
  }
  instance_options { are_legacy_imds_endpoints_disabled = true }
  metadata = {
    ssh_authorized_keys = trimspace(file(pathexpand(var.ssh_public_key_path)))
    user_data = base64encode("#cloud-config\n${yamlencode({
      package_update = true
      packages       = ["docker.io", "docker-compose-v2", "python3-venv", "curl", "iptables-persistent"]
      # 보안점검 2026-10-21 #3: 배포 전용 계정 deploy — sudo는 release.sh·push-fe.sh·push-nginx.sh 세 명령뿐 (ubuntu 계정은 운영자 Bastion 접속용)
      users = ["default", { name = "deploy", shell = "/bin/bash", lock_passwd = true,
      ssh_authorized_keys = compact([trimspace(var.runner_ssh_public_key)]) }]
      write_files = [
        { path = "/etc/sudoers.d/deploy", permissions = "0440", content = file("${path.module}/templates/sudoers-deploy") },
        { path = "/opt/photoguard/bin/push-fe.sh", permissions = "0755", content = file("${path.module}/templates/push-fe.sh") },
        { path = "/opt/photoguard/release.sh", permissions = "0700", content = file("${path.module}/templates/release.sh") },
        { path = "/opt/photoguard/bootstrap.sh", permissions = "0700", content = file("${path.module}/templates/bootstrap.sh") },
        { path = "/opt/photoguard/fetch-secret.py", permissions = "0700", content = file("${path.module}/templates/fetch-secret.py") },
        { path = "/opt/photoguard/node.json", permissions = "0600", content = jsonencode({ role = each.value.role, secret_id = oci_vault_secret.node[each.value.role].id, region = var.region, private_ip = each.value.ip }) },
        { path = "/opt/photoguard/compose.yaml", permissions = "0600", content = file("${path.module}/templates/${each.value.role}.compose.yaml") },
        { path = "/opt/photoguard/bin/push-nginx.sh", permissions = "0755", content = file("${path.module}/templates/push-nginx.sh") },
        { path = "/opt/photoguard/nginx/nginx.conf", permissions = "0644", content = file("${path.module}/../../deploy/nginx.conf") },
        { path = "/opt/photoguard/nginx/realip.conf", permissions = "0644", content = file("${path.module}/templates/realip.conf") },
        { path = "/opt/photoguard/db-init.sh", permissions = "0644", content = file("${path.module}/templates/db-init.sh") },
        { path = "/opt/photoguard/replica.sh", permissions = "0755", content = file("${path.module}/templates/replica.sh") },
        { path = "/etc/systemd/system/photoguard-purge.service", permissions = "0644", content = file("${path.module}/templates/photoguard-purge.service") },
        { path = "/etc/systemd/system/photoguard-purge.timer", permissions = "0644", content = file("${path.module}/templates/photoguard-purge.timer") },
        { path = "/etc/systemd/system/photoguard-bootstrap.service", permissions = "0644", content = file("${path.module}/templates/photoguard-bootstrap.service") }
      ]
      runcmd = [["systemctl", "enable", "--now", "docker"], ["systemctl", "daemon-reload"], ["systemctl", "enable", "--now", "--no-block", "photoguard-bootstrap"]]
    })}")
  }
  freeform_tags = merge(local.tags, { role = each.value.role })
  # bootstrap은 처음 부팅할 때만 실행. image 자동 갱신·템플릿(cloud-init metadata) 수정으로 VM이 교체되지 않게 한다 —
  # 템플릿 변경은 Bastion으로 파일을 반영하고 서비스를 재시작한다(README 운영 주의점).
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [source_details[0].source_id, metadata]
  }
  depends_on = [oci_core_route_table.private, oci_core_network_security_group_security_rule.web_out, oci_core_network_security_group_security_rule.services_out]
}
