mock_provider "oci" {
  mock_data "oci_identity_region_subscriptions" {
    defaults = { region_subscriptions = [{ region_name = "ap-osaka-1", is_home_region = true }] }
  }
  mock_data "oci_identity_availability_domains" {
    defaults = { availability_domains = [{ name = "test:AP-OSAKA-1-AD-1" }] }
  }
  mock_data "oci_core_services" {
    defaults = { services = [{ id = "ocid1.service.mock", cidr_block = "all-kix-services-in-oracle-services-network" }] }
  }
  mock_data "oci_objectstorage_namespace" {
    defaults = { namespace = "testnamespace" }
  }
  mock_resource "oci_bastion_bastion" {
    defaults = { private_endpoint_ip_address = "10.42.10.5" }
  }
  mock_resource "oci_load_balancer_load_balancer" {
    defaults = { ip_address_details = [{ ip_address = "203.0.113.20" }] }
  }
}
mock_provider "oci" { alias = "home" }
mock_provider "random" {
  mock_resource "random_password" { defaults = { result = "mockOnlyNotARealSecret012345678901234567890123456789" } }
  mock_resource "random_id" { defaults = { b64_std = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=" } }
}
variables {
  tenancy_ocid         = "ocid1.tenancy.mock"
  compartment_ocid     = "ocid1.compartment.mock"
  image_ocid           = "ocid1.image.mock"
  ssh_public_key_path  = "tests/fixture.txt"
  tls_certificate_path = "tests/fixture.txt"
  tls_private_key_path = "tests/fixture.txt"
  admin_cidrs          = ["203.0.113.10/32"]
  api_hostname         = "api.example.com"
  allowed_origins      = ["https://app.example.com"]
  topology             = "ha" # 루트의 terraform.tfvars(실환경 값)가 시험에 섞이지 않게 명시
}
run "demo_topology" {
  # 빈 상태에서 plan (apply 런 뒤에 두면 ha→demo 축소가 prevent_destroy에 걸린다 — 실환경에서도 의도된 보호)
  command = plan
  variables { topology = "demo" }
  assert {
    condition     = keys(oci_core_instance.node) == ["backend1", "db1"] && sum([for n in oci_core_instance.node : n.shape_config[0].ocpus]) == 4 && sum([for n in oci_core_instance.node : n.shape_config[0].memory_in_gbs]) == 24
    error_message = "demo 토폴로지는 backend1 + db1 (2/12 ×2) = 4 OCPU/24 GB."
  }
  assert {
    condition     = keys(oci_vault_secret.node) == ["api", "primary"] && keys(oci_identity_dynamic_group.node) == ["api", "primary"] && length(oci_load_balancer_backend.api) == 1
    error_message = "없는 역할(standby)의 secret·dynamic group·LB backend를 만들지 않는다."
  }
}
run "free_topology_with_demo_host" {
  command = plan
  variables {
    topology         = "free"
    enable_demo_host = true
    demo_image_ocid  = "ocid1.image.mock-amd"
  }
  assert {
    condition     = keys(oci_core_instance.node) == ["backend1", "backend2", "db1"] && sum([for n in oci_core_instance.node : n.shape_config[0].ocpus]) == 4 && sum([for n in oci_core_instance.node : n.shape_config[0].memory_in_gbs]) == 24 && sum([for n in oci_core_instance.node : n.source_details[0].boot_volume_size_in_gbs]) == 150
    error_message = "free 토폴로지는 backend×2 + db1 = 4 OCPU/24 GB, 부트 150 GB (PAYG A1 무료분·볼륨 200 GB 안)."
  }
  assert {
    condition     = length(oci_load_balancer_backend.api) == 2 && keys(oci_vault_secret.node) == ["api", "primary"]
    error_message = "LB backend 2개, standby 역할 자원 없음."
  }
  assert {
    condition     = length(oci_core_instance.demo_host) == 1 && oci_core_instance.demo_host[0].shape == "VM.Standard.E2.1.Micro" && tostring(oci_core_instance.demo_host[0].create_vnic_details[0].assign_public_ip) == "true"
    error_message = "데모 호스트는 Always Free Micro, 공인 IP."
  }
  assert {
    condition     = length(oci_core_network_security_group.demo) == 1 && length(oci_core_network_security_group_security_rule.demo_in) == 3
    error_message = "데모 호스트는 자기 NSG(22/80/443)만 쓴다."
  }
}
run "default_topology" {
  command = apply
  assert {
    condition     = length(oci_core_instance.node) == 4 && sum([for n in oci_core_instance.node : n.shape_config[0].ocpus]) == 4 && sum([for n in oci_core_instance.node : n.shape_config[0].memory_in_gbs]) == 24
    error_message = "기본 서버는 A1 4 OCPU / 24 GB 총량이어야 합니다."
  }
  assert {
    condition     = alltrue([for n in oci_core_instance.node : tostring(n.create_vnic_details[0].assign_public_ip) == "false"]) && alltrue([for k in ["app", "data"] : oci_core_subnet.main[k].prohibit_public_ip_on_vnic])
    error_message = "앱/DB 노드와 subnet은 private이어야 합니다."
  }
  assert {
    condition     = length(oci_objectstorage_bucket.optional) == 0 && length(oci_queue_queue.optional) == 0 && length(oci_email_sender.optional) == 0
    error_message = "최신 코드에서 사용하지 않는 서비스는 기본 미생성입니다."
  }
  assert {
    condition     = oci_load_balancer_load_balancer.main.shape_details[0].maximum_bandwidth_in_mbps == 10 && oci_load_balancer_listener.https.port == 443
    error_message = "LB는 10Mbps / HTTPS만 허용합니다."
  }
  assert {
    condition     = length(oci_vault_secret.node) == 3 && length(oci_identity_dynamic_group.node) == 3
    error_message = "API, primary, standby 비밀 권한이 분리되어야 합니다."
  }

  assert {
    condition     = !strcontains(base64decode(oci_core_instance.node["backend1"].metadata.user_data), "DATABASE_URL=") && !strcontains(base64decode(oci_core_instance.node["backend1"].metadata.user_data), "SECRETS_KEY=")
    error_message = "cloud-init에 실제 비밀값을 넣지 않습니다."
  }
  assert {
    condition     = alltrue([for n in oci_core_instance.node : length(n.metadata.user_data) < 30000])
    error_message = "cloud-init 데이터가 OCI metadata 한도 여유를 초과합니다."
  }

}
run "optional_services" {
  command = apply
  variables {
    enable_object_storage = true
    enable_queue          = true
    enable_email          = true
    email_domain          = "example.com"
    email_sender          = "noreply@example.com"
    alarm_topic_ocid      = "ocid1.onstopic.mock"
  }
  assert {
    condition     = length(oci_queue_queue.optional) == 1 && oci_queue_queue.optional[0].dead_letter_queue_delivery_count == 5 && oci_objectstorage_bucket.optional[0].access_type == "NoPublicAccess" && length(oci_email_dkim.optional) == 1
    error_message = "선택 서비스는 private bucket, DLQ, DKIM을 구성해야 합니다."
  }
}
run "reject_world_ssh" {
  command = plan
  variables { admin_cidrs = ["0.0.0.0/0"] }
  expect_failures = [var.admin_cidrs]
}
run "reject_http_frontend" {
  command = plan
  variables { allowed_origins = ["http://app.example.com"] }
  expect_failures = [var.allowed_origins]
}
