# Two private, versioned buckets encrypted with the Vault master key:
# - tfstate: OpenTofu state for all OCI and GitHub infrastructure
# - backups: encrypted, versioned off-site backups from the Mac (step 9)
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
  versioning     = "Enabled"
  kms_key_id     = oci_kms_key.master.id
  storage_tier   = "Standard"

  depends_on = [oci_identity_policy.object_storage_uses_vault]

  lifecycle {
    prevent_destroy = true
  }
}
