# Two private buckets encrypted with the Vault master key:
# - tfstate: versioned OpenTofu state for every root module
# - backups: nightly copies of the journal and of the Mac's own settings files, which
#   can't be overwritten or deleted for 30 days (retention rule)
# Always Free covers 10 GB of Standard storage on a Pay As You Go account.

data "oci_objectstorage_namespace" "this" {
  compartment_id = var.tenancy_ocid
}

resource "oci_identity_policy" "object_storage_uses_vault" {
  # Object Storage must be allowed to use the master key before a bucket can
  # be encrypted with it.
  compartment_id = oci_identity_compartment.platform.id
  name           = "object-storage-uses-master-key"
  description    = "Lets Object Storage encrypt platform buckets with the Vault master key"
  statements = [
    "Allow service objectstorage-${var.region} to use keys in compartment id ${oci_identity_compartment.platform.id} where target.key.id = '${oci_kms_key.master.id}'",
  ]
}

# A new policy takes a little while to apply everywhere. Without this pause the buckets are
# created before Object Storage may use the key, and fail with NotAuthorizedOrFoundKmsKey.
resource "terraform_data" "key_policy_settled" {
  triggers_replace = oci_identity_policy.object_storage_uses_vault.id

  provisioner "local-exec" {
    command = "sleep 60"
  }
}

resource "oci_objectstorage_bucket" "tfstate" {
  compartment_id = oci_identity_compartment.platform.id
  namespace      = data.oci_objectstorage_namespace.this.namespace
  name           = "platform-tfstate"
  access_type    = "NoPublicAccess"
  versioning     = "Enabled"
  kms_key_id     = oci_kms_key.master.id
  storage_tier   = "Standard"

  depends_on = [terraform_data.key_policy_settled]

  lifecycle {
    prevent_destroy = true
  }
}

resource "oci_objectstorage_bucket" "backups" {
  compartment_id = oci_identity_compartment.platform.id
  namespace      = data.oci_objectstorage_namespace.this.namespace
  name           = "platform-backups"
  access_type    = "NoPublicAccess"
  kms_key_id     = oci_kms_key.master.id
  storage_tier   = "Standard"

  # Past copies can't be overwritten or deleted for 30 days. OCI doesn't allow
  # retention rules alongside versioning, so this bucket uses retention instead.
  # The rule is not locked: locking is irreversible (even for Oracle Support),
  # so it's a separate decision once the backup job has run cleanly.
  versioning = "Disabled"

  retention_rules {
    display_name = "keep-30-days"
    duration {
      time_amount = 30
      time_unit   = "DAYS"
    }
  }

  depends_on = [terraform_data.key_policy_settled]

  lifecycle {
    prevent_destroy = true
  }
}

# The Mac adds a new copy each night and reads copies back to prove they restore (B132).
# It has no permission to overwrite or delete one, whatever the retention rule says.
resource "oci_identity_policy" "mac_backups" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "mac-adds-and-reads-backups"
  description    = "The Mac may add, list and read objects in the backups bucket, never overwrite or delete them"
  statements = [
    "Allow group ${oci_identity_group.mac.name} to manage objects in compartment id ${oci_identity_compartment.platform.id} where all {target.bucket.name = '${oci_objectstorage_bucket.backups.name}', any {request.permission = 'OBJECT_CREATE', request.permission = 'OBJECT_INSPECT', request.permission = 'OBJECT_READ'}}",
  ]
}
