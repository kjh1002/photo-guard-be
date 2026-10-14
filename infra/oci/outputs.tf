output "deployment" {
  description = "배포 스크립트 입력. 인증 비밀은 포함하지 않습니다."
  value = {
    region      = var.region
    profile     = var.oci_profile
    bastion_id  = oci_bastion_bastion.main.id
    lb_id       = oci_load_balancer_load_balancer.main.id
    backend_set = oci_load_balancer_backend_set.api.name
    api_url     = "https://${var.api_hostname}"
    nodes       = { for k, v in local.nodes : k => { id = oci_core_instance.node[k].id, ip = v.ip, role = v.role } }
  }
}
output "cloudflare_dns" {
  value = {
    name    = var.api_hostname
    type    = "A"
    content = oci_load_balancer_load_balancer.main.ip_address_details[0].ip_address
    proxied = true
    tls     = "Full (strict)"
  }
}
output "image_ocid" { value = oci_core_instance.node["backend1"].source_details[0].source_id }
output "email_dkim" {
  value = var.enable_email ? {
    type    = "CNAME"
    name    = oci_email_dkim.optional[0].dns_subdomain_name
    content = oci_email_dkim.optional[0].cname_record_value
    proxied = false
  } : null
}
output "queue_id" { value = try(oci_queue_queue.optional[0].id, null) }
output "bucket_name" { value = try(oci_objectstorage_bucket.optional[0].name, null) }
