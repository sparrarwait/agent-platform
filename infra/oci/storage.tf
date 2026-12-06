# Two private, versioned buckets encrypted with the Vault master key:
# - tfstate: OpenTofu state for all OCI and GitHub infrastructure
# - backups: encrypted nightly journal and Mac backups, kept 30 days and
#   not overwritable (retention rule)
# Always Free covers 20 GB in total.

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

resource "oci_objectstorage_bucket" "tfstate" {
  compartment_id = oci_identity_compartment.platform.id
  namespace      = data.oci_objectstorage_namespace.this.namespace
  name           = "platform-tfstate"
  access_type    = "NoPublicAccess"
  versioning     = "Enabled"
  kms_key_id     = oci_kms_key.master.id
  storage_tier   = "Standard"

  depends_on = [oci_identity_policy.object_storage_uses_vault]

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

  depends_on = [oci_identity_policy.object_storage_uses_vault]

  lifecycle {
    prevent_destroy = true
  }
}
