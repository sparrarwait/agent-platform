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

output "egress_ip" {
  description = "Stable outbound address: allow-list it on Trading 212 API keys."
  value       = oci_core_nat_gateway.egress.nat_ip
  sensitive   = true
}

output "reporting_apex_url" {
  description = "APEX for the reporting database (reachable only via the platform NAT address)."
  value       = oci_database_autonomous_database.reporting.connection_urls[0].apex_url
  sensitive   = true
}

output "mac_user_id" {
  description = "The Mac's Vault identity (goes in its ~/.oci/config on the Mac)."
  value       = oci_identity_user.mac.id
  sensitive   = true
}
