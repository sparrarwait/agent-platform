output "compartment_id" {
  description = "Platform compartment."
  value       = oci_identity_compartment.platform.id
  sensitive   = true
}

output "private_subnet_id" {
  description = "Subnet for platform hosts (next PR adds the watchman instance)."
  value       = oci_core_subnet.private.id
  sensitive   = true
}

output "vault_id" {
  description = "Vault holding runtime secrets."
  value       = oci_kms_vault.platform.id
  sensitive   = true
}

output "state_bucket" {
  description = "Bucket that will hold OpenTofu state."
  value       = oci_objectstorage_bucket.tfstate.name
}
