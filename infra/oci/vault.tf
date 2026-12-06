# OCI Vault is the single store of record for runtime secrets (decision B5).
# A DEFAULT vault is free; a virtual private vault is not.
resource "oci_kms_vault" "platform" {
  compartment_id = oci_identity_compartment.platform.id
  display_name   = "platform"
  vault_type     = "DEFAULT"
}

# HSM-protected master key: wraps the secrets and encrypts the buckets.
# Always Free includes 20 HSM key versions.
resource "oci_kms_key" "master" {
  compartment_id      = oci_identity_compartment.platform.id
  display_name        = "platform-master"
  management_endpoint = oci_kms_vault.platform.management_endpoint
  protection_mode     = "HSM"

  key_shape {
    algorithm = "AES"
    length    = 32
  }

  lifecycle {
    prevent_destroy = true
  }
}
