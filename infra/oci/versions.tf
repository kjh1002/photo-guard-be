terraform {
  required_version = ">= 1.9.0, < 2.0.0"
  required_providers {
    oci    = { source = "oracle/oci", version = "~> 8.0" }
    random = { source = "hashicorp/random", version = "~> 3.7" }
  }
}
provider "oci" {
  region              = var.region
  config_file_profile = var.oci_profile
}
# IAM은 테넌시 home region에서 생성. 운영 리전과 달라도 자동으로 맞춘다.
data "oci_identity_region_subscriptions" "main" { tenancy_id = var.tenancy_ocid }
provider "oci" {
  alias               = "home"
  region              = one([for r in data.oci_identity_region_subscriptions.main.region_subscriptions : r.region_name if r.is_home_region])
  config_file_profile = var.oci_profile
}
