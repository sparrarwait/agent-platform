# State lives in the private, versioned platform-tfstate bucket (decisions B60 and B133).
# infra/oci/backend.tf explains the settings; the endpoint comes from -backend-config.
terraform {
  backend "s3" {
    bucket  = "platform-tfstate"
    key     = "tailscale/terraform.tfstate"
    region  = "uk-london-1"
    profile = "oci-tfstate"

    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
    skip_s3_checksum            = true
    use_path_style              = true
    use_lockfile                = true
  }
}
