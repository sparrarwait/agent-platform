# State lives in the private, versioned, Vault-encrypted platform-tfstate bucket
# (decision B60), reached through Object Storage's S3-compatible API because
# OpenTofu has no native OCI backend.
#
# The endpoint contains the tenancy's Object Storage namespace, so it is not
# committed: scripts/oci-state-to-bucket.sh writes it to a file outside the repo
# and passes it with -backend-config. The credentials are a customer secret key
# kept in Cloud Shell's ~/.aws/credentials under the profile below.
#
# First apply only: the bucket doesn't exist yet, so README.md has you create
# backend_override.tf (git-ignored) to keep state local until the bucket is up.
terraform {
  backend "s3" {
    bucket  = "platform-tfstate"
    key     = "oci/terraform.tfstate"
    region  = "uk-london-1"
    profile = "oci-tfstate"

    # Object Storage is not AWS: no STS, IAM, account ID or EC2 metadata.
    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
    skip_s3_checksum            = true
    use_path_style              = true

    # Lock file beside the state, using conditional writes.
    use_lockfile = true
  }
}
