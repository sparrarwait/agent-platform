# Everything the platform owns lives in one compartment, so policies, budgets
# and clean-up have a single boundary.
resource "oci_identity_compartment" "platform" {
  compartment_id = var.tenancy_ocid
  name           = "agent-platform"
  description    = "Agent platform: watchman, backups, secrets, stable egress"
  enable_delete  = false
}
