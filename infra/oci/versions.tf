terraform {
  required_version = ">= 1.10"

  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 9.15"
    }
  }

  # State is local for the first apply, in Cloud Shell's home directory.
  # Once the state bucket below exists, it moves there (see README.md).
}

provider "oci" {
  region              = var.region
  auth                = var.oci_auth
  config_file_profile = var.oci_profile
}
