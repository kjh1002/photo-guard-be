data "oci_objectstorage_namespace" "main" { compartment_id = var.compartment_ocid }
resource "oci_objectstorage_bucket" "optional" {
  count          = var.enable_object_storage ? 1 : 0
  compartment_id = var.compartment_ocid
  namespace      = data.oci_objectstorage_namespace.main.namespace
  name           = "${var.name}-private"
  access_type    = "NoPublicAccess"
  storage_tier   = "Standard"
  versioning     = "Disabled"
  freeform_tags  = local.tags
  # 현재 앱은 사진을 저장하지 않는다. 서비스 기본 암호화 사용.
}
resource "oci_queue_queue" "optional" {
  count                            = var.enable_queue ? 1 : 0
  compartment_id                   = var.compartment_ocid
  display_name                     = "${var.name}-jobs"
  retention_in_seconds             = 86400
  visibility_in_seconds            = 60
  timeout_in_seconds               = 20
  dead_letter_queue_delivery_count = 5
  freeform_tags                    = local.tags
}
resource "oci_email_email_domain" "optional" {
  count          = var.enable_email ? 1 : 0
  compartment_id = var.compartment_ocid
  name           = var.email_domain
  lifecycle {
    precondition {
      condition     = var.email_domain != null && var.email_sender != null
      error_message = "메일을 활성화하면 email_domain과 email_sender를 지정하세요."
    }
  }
}
resource "oci_email_dkim" "optional" {
  count           = var.enable_email ? 1 : 0
  email_domain_id = oci_email_email_domain.optional[0].id
  name            = "photoguard"
  description     = "Add the output CNAME to existing Cloudflare DNS (DNS-only)"
}
resource "oci_email_sender" "optional" {
  count          = var.enable_email ? 1 : 0
  compartment_id = var.compartment_ocid
  email_address  = var.email_sender
  depends_on     = [oci_email_email_domain.optional]
}
resource "oci_logging_log_group" "main" {
  compartment_id = var.compartment_ocid
  display_name   = "${var.name}-logs"
  freeform_tags  = local.tags
}
resource "oci_logging_log" "lb_error" {
  display_name       = "lb-errors"
  log_group_id       = oci_logging_log_group.main.id
  log_type           = "SERVICE"
  is_enabled         = true
  retention_duration = 30
  configuration {
    compartment_id = var.compartment_ocid
    source {
      category    = "error"
      resource    = oci_load_balancer_load_balancer.main.id
      service     = "loadbalancer"
      source_type = "OCISERVICE"
    }
  }
}
resource "oci_monitoring_alarm" "cpu" {
  count                                         = var.alarm_topic_ocid == null ? 0 : 1
  compartment_id                                = var.compartment_ocid
  display_name                                  = "${var.name}-cpu-high"
  metric_compartment_id                         = var.compartment_ocid
  namespace                                     = "oci_computeagent"
  query                                         = "CpuUtilization[5m]{${join(" || ", [for n in oci_core_instance.node : "resourceId = \"${n.id}\""])}}.mean() > 85"
  severity                                      = "WARNING"
  is_enabled                                    = true
  destinations                                  = [var.alarm_topic_ocid]
  pending_duration                              = "PT5M"
  is_notifications_per_metric_dimension_enabled = true
}
