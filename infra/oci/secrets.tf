resource "random_password" "secret" {
  for_each = toset(["postgres", "svc_api", "svc_cli", "replication", "redis", "partner", "session"])
  length   = 48
  special  = false
}
resource "random_id" "encryption" { byte_length = 32 }
resource "oci_kms_vault" "main" {
  compartment_id = var.compartment_ocid
  display_name   = "${var.name}-vault"
  vault_type     = "DEFAULT"
  freeform_tags  = local.tags
}
resource "oci_kms_key" "main" {
  compartment_id      = var.compartment_ocid
  display_name        = "${var.name}-key"
  management_endpoint = oci_kms_vault.main.management_endpoint
  protection_mode     = "SOFTWARE"
  key_shape {
    algorithm = "AES"
    length    = 32
  }
}
locals {
  api_env = {
    DATABASE_URL    = "postgresql+psycopg://svc_api:${random_password.secret["svc_api"].result}@10.42.20.11/photoguard"
    REDIS_URL       = "redis://:${random_password.secret["redis"].result}@10.42.20.11:6379/0"
    PARTNER_PEPPER  = random_password.secret["partner"].result
    SESSION_PEPPER  = random_password.secret["session"].result
    SECRETS_KEY     = random_id.encryption.b64_std
    ALLOWED_ORIGINS = jsonencode(var.allowed_origins)
    APP_DEBUG       = "false"
  }
  secret_env = {
    api = local.api_env
    primary = merge(local.api_env, {
      POSTGRES_DB          = "photoguard"
      POSTGRES_USER        = "photoguard_admin"
      POSTGRES_PASSWORD    = random_password.secret["postgres"].result
      SVC_API_DB_PASSWORD  = random_password.secret["svc_api"].result
      SVC_CLI_DB_PASSWORD  = random_password.secret["svc_cli"].result
      REPLICATION_PASSWORD = random_password.secret["replication"].result
      REDIS_PASSWORD       = random_password.secret["redis"].result
      PG_ADMIN_URL         = "postgresql+psycopg://photoguard_admin:${random_password.secret["postgres"].result}@127.0.0.1/photoguard"
      PG_CLI_URL           = "postgresql+psycopg://svc_cli:${random_password.secret["svc_cli"].result}@127.0.0.1/photoguard"
    })
    standby = {
      REPLICATION_PASSWORD = random_password.secret["replication"].result
      REDIS_PASSWORD       = random_password.secret["redis"].result
    }
  }
}
resource "oci_vault_secret" "node" {
  for_each       = local.roles
  compartment_id = var.compartment_ocid
  vault_id       = oci_kms_vault.main.id
  key_id         = oci_kms_key.main.id
  secret_name    = "${var.name}-${each.key}"
  secret_content {
    content_type = "BASE64"
    content      = base64encode(jsonencode(local.secret_env[each.key]))
  }
}
resource "oci_identity_dynamic_group" "node" {
  provider       = oci.home
  for_each       = local.roles
  compartment_id = var.tenancy_ocid
  name           = "${var.name}-${each.key}"
  description    = "PhotoGuard ${each.key} instances only"
  matching_rule  = "Any {${join(", ", [for name, node in local.nodes : "instance.id = '${oci_core_instance.node[name].id}'" if node.role == each.key])}}"
}
resource "oci_identity_policy" "secrets" {
  provider       = oci.home
  compartment_id = var.compartment_ocid
  name           = "${var.name}-secrets"
  description    = "One secret per instance role; no application access to migration credentials"
  statements = [for role in sort(tolist(local.roles)) :
    "Allow dynamic-group ${oci_identity_dynamic_group.node[role].name} to read secret-bundles in compartment id ${var.compartment_ocid} where target.secret.id = '${oci_vault_secret.node[role].id}'"
  ]
}
