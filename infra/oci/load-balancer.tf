resource "oci_load_balancer_load_balancer" "main" {
  compartment_id             = var.compartment_ocid
  display_name               = "${var.name}-lb"
  shape                      = "flexible"
  is_private                 = false
  subnet_ids                 = [oci_core_subnet.main["public"].id]
  network_security_group_ids = [oci_core_network_security_group.main["lb"].id]
  shape_details {
    minimum_bandwidth_in_mbps = 10
    maximum_bandwidth_in_mbps = 10
  }
  freeform_tags = local.tags
}
resource "oci_load_balancer_backend_set" "api" {
  load_balancer_id = oci_load_balancer_load_balancer.main.id
  name             = "api"
  policy           = "ROUND_ROBIN"
  health_checker {
    protocol          = "HTTP"
    port              = 8080
    url_path          = "/api/v1/health"
    return_code       = 200
    interval_ms       = 10000
    timeout_in_millis = 3000
    retries           = 3
  }
}
resource "oci_load_balancer_backend" "api" {
  for_each         = { for k, v in local.nodes : k => v if v.role == "api" }
  load_balancer_id = oci_load_balancer_load_balancer.main.id
  backendset_name  = oci_load_balancer_backend_set.api.name
  ip_address       = each.value.ip
  port             = 8080
  # 배포 스크립트가 일시적으로 drain을 사용. 정상 완료 시 원복한다.
}
resource "oci_load_balancer_certificate" "origin" {
  load_balancer_id   = oci_load_balancer_load_balancer.main.id
  certificate_name   = "origin-${substr(sha256(file(pathexpand(var.tls_certificate_path))), 0, 12)}"
  public_certificate = file(pathexpand(var.tls_certificate_path))
  private_key        = file(pathexpand(var.tls_private_key_path))
  ca_certificate     = var.tls_ca_certificate_path == null ? null : file(pathexpand(var.tls_ca_certificate_path))
  lifecycle { create_before_destroy = true }
}
resource "oci_load_balancer_listener" "https" {
  load_balancer_id         = oci_load_balancer_load_balancer.main.id
  name                     = "https"
  default_backend_set_name = oci_load_balancer_backend_set.api.name
  port                     = 443
  protocol                 = "HTTP"
  connection_configuration { idle_timeout_in_seconds = 120 }
  ssl_configuration {
    certificate_name        = oci_load_balancer_certificate.origin.certificate_name
    verify_peer_certificate = false
    protocols               = ["TLSv1.2", "TLSv1.3"]
    cipher_suite_name       = "oci-modern-ssl-cipher-suite-v1"
  }
}
