variable "region" {
  type    = string
  default = "ap-osaka-1"
}
variable "oci_profile" {
  type    = string
  default = "DEFAULT"
}
variable "tenancy_ocid" { type = string }
variable "compartment_ocid" { type = string }
variable "name" {
  type    = string
  default = "photoguard"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,19}$", var.name))
    error_message = "name: lowercase letters/digits/hyphens, 3-20 characters."
  }
}
variable "ssh_public_key_path" { type = string }
variable "admin_cidrs" {
  description = "Bastion 접속 허용 공인 IPv4 CIDR. 운영자/CI runner의 고정 egress IP."
  type        = list(string)
  validation {
    condition     = length(var.admin_cidrs) > 0 && alltrue([for c in var.admin_cidrs : can(cidrnetmask(c)) && c != "0.0.0.0/0"])
    error_message = "운영자 공인 IPv4 CIDR을 지정하세요. 0.0.0.0/0은 허용하지 않습니다."
  }
}
variable "api_hostname" {
  type = string
  validation {
    condition     = can(regex("^[a-zA-Z0-9.-]+\\.[a-zA-Z]{2,}$", var.api_hostname))
    error_message = "api.example.com 형태의 호스트명을 지정하세요."
  }
}
variable "allowed_origins" {
  description = "기존 프론트엔드 HTTPS origin. 첫 항목으로 세션 화면 URL을 생성합니다."
  type        = list(string)
  validation {
    condition     = length(var.allowed_origins) > 0 && alltrue([for o in var.allowed_origins : can(regex("^https://[a-zA-Z0-9.-]+(:[0-9]+)?$", o))])
    error_message = "경로/마지막 슬래시 없이 HTTPS origin을 1개 이상 지정하세요."
  }
}
variable "tls_certificate_path" {
  description = "API 도메인의 Cloudflare Origin 인증서 또는 공인 인증서 PEM 파일."
  type        = string
}
variable "tls_private_key_path" { type = string }
variable "tls_ca_certificate_path" {
  description = "필요할 경우 intermediate/CA PEM. Cloudflare Origin CA 사용 시 해당 CA 인증서."
  type        = string
  default     = null
}
variable "topology" {
  description = "ha: backend×2 + primary/standby (1 OCPU/6 GB ×4). free: backend×2 (1/6) + db1 (2/12) = 4 OCPU/24 GB·150 GB — PAYG 테넌시 A1 무료분 안, 데모 호스트 자리 남김. demo: backend1 + db1 (2/12 ×2)."
  type        = string
  default     = "ha"
  validation {
    condition     = contains(["ha", "free", "demo"], var.topology)
    error_message = "topology는 ha, free, demo 중 하나."
  }
}
variable "image_ocid" {
  description = "null이면 Ubuntu 24.04 ARM64 최신 호환 이미지 조회. 운영에서는 첫 배포의 OCID로 고정 권장."
  type        = string
  default     = null
}
variable "availability_domain" {
  type    = string
  default = null
}
variable "origin_ingress_cidrs" {
  description = "LB 443 허용 IPv4 CIDR. Cloudflare 공식 목록(2026-10-14 확인)."
  type        = list(string)
  default     = ["173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22"]
  validation {
    condition     = length(var.origin_ingress_cidrs) > 0 && alltrue([for c in var.origin_ingress_cidrs : can(cidrnetmask(c)) && c != "0.0.0.0/0"])
    error_message = "제한된 IPv4 CIDR 목록을 지정하세요."
  }
}
variable "enable_object_storage" {
  type    = bool
  default = false
}
variable "enable_queue" {
  type    = bool
  default = false
}
variable "enable_email" {
  type    = bool
  default = false
}
variable "email_domain" {
  type    = string
  default = null
}
variable "email_sender" {
  type    = string
  default = null
}
variable "alarm_topic_ocid" {
  description = "기존 ONS topic OCID. null이면 알람 생성 안 함. 구독 검증은 별도."
  type        = string
  default     = null
}
