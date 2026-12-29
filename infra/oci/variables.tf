# Nothing identifying is committed: the tenancy ID and alert email are passed
# in as environment variables (TF_VAR_tenancy_ocid, TF_VAR_alert_email).

variable "tenancy_ocid" {
  description = "Tenancy OCID. In Cloud Shell: export TF_VAR_tenancy_ocid=\"$OCI_TENANCY\"."
  type        = string
  sensitive   = true
}

variable "alert_email" {
  description = "Where budget and change alerts go (B305). The Mac's Oracle user gets the same address with +agent-platform-mac added."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[^@\\s,]+@[^@\\s,]+$", var.alert_email))
    error_message = "Use one email address, for example you@example.com."
  }
}

variable "region" {
  description = "Home region (decision B19). It can never change."
  type        = string
  default     = "uk-london-1"
}

variable "oci_auth" {
  description = "Provider auth: SecurityToken (browser session from `oci session authenticate`, B96) or APIKey (Cloud Shell break-glass)."
  type        = string
  default     = "SecurityToken"

  validation {
    condition     = contains(["SecurityToken", "APIKey"], var.oci_auth)
    error_message = "Use SecurityToken on the Mac, or APIKey in Cloud Shell."
  }
}

variable "oci_profile" {
  description = "Profile in ~/.oci/config: the one `oci session authenticate --profile-name` wrote."
  type        = string
  default     = "agent-platform"
}

variable "budget_usd" {
  description = "Monthly budget tripwire in US dollars. Any spend means something left the free tier."
  type        = number
  default     = 1
}

variable "vcn_cidr" {
  description = "Private address range for the platform network."
  type        = string
  default     = "10.20.0.0/16"
}

variable "private_subnet_cidr" {
  description = "Private subnet for platform hosts. No public addresses."
  type        = string
  default     = "10.20.1.0/24"
}

variable "reporting_admin_password" {
  description = "ADMIN password for the reporting database. Generate it in Bitwarden and pass as TF_VAR_reporting_admin_password; it is only used at creation."
  type        = string
  sensitive   = true

  validation {
    condition     = length(var.reporting_admin_password) >= 12 && length(var.reporting_admin_password) <= 30
    error_message = "Autonomous Database passwords must be 12 to 30 characters."
  }
}


variable "watchman_ad_index" {
  description = "Availability domain for the watchman. Change it if A1 reports 'Out of host capacity'."
  type        = number
  default     = 0
}

variable "mac_api_public_key" {
  description = "PEM public key the Mac generated for its Vault identity. Leave unset until the Mac is built."
  type        = string
  default     = null

  validation {
    condition     = var.mac_api_public_key == null || can(regex("^-----BEGIN PUBLIC KEY-----", var.mac_api_public_key))
    error_message = "Paste the PEM public key, starting with -----BEGIN PUBLIC KEY-----."
  }
}
