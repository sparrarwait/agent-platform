# The reporting feed (decisions B111 and B112): the Mac adds a Parquet copy of the journal
# each night, and the reporting database loads it from here. One way only: the Mac can't
# read this bucket, and the database can't write to it.

resource "oci_identity_policy" "feed_lifecycle" {
  # Object Storage deletes expired objects itself, and needs permission to. This names the
  # feed bucket alone, so the service can never clear out backups or state.
  compartment_id = oci_identity_compartment.platform.id
  name           = "object-storage-expires-the-feed"
  description    = "Lets Object Storage delete old copies in the reporting feed bucket, and nowhere else"
  statements = [
    "Allow service objectstorage-${var.region} to manage object-family in compartment id ${oci_identity_compartment.platform.id} where target.bucket.name = 'platform-reporting-feed'",
  ]
}

resource "oci_objectstorage_bucket" "feed" {
  # Every copy is the whole journal, so no history is kept here: the backups bucket does that.
  compartment_id = oci_identity_compartment.platform.id
  namespace      = data.oci_objectstorage_namespace.this.namespace
  name           = "platform-reporting-feed"
  access_type    = "NoPublicAccess"
  versioning     = "Disabled"
  kms_key_id     = oci_kms_key.master.id
  storage_tier   = "Standard"

  depends_on = [terraform_data.key_policy_settled]
}

resource "terraform_data" "feed_policy_settled" {
  triggers_replace = oci_identity_policy.feed_lifecycle.id

  provisioner "local-exec" {
    command = "sleep 60"
  }
}

resource "oci_objectstorage_object_lifecycle_policy" "feed" {
  namespace = data.oci_objectstorage_namespace.this.namespace
  bucket    = oci_objectstorage_bucket.feed.name

  rules {
    name        = "delete-after-7-days"
    action      = "DELETE"
    is_enabled  = true
    target      = "objects"
    time_amount = 7
    time_unit   = "DAYS"
  }

  depends_on = [terraform_data.feed_policy_settled]
}

resource "oci_identity_policy" "mac_feed" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "mac-adds-to-the-feed"
  description    = "The Mac may add objects to the reporting feed bucket, never read, overwrite or delete them"
  statements = [
    "Allow group ${oci_identity_group.mac.name} to manage objects in compartment id ${oci_identity_compartment.platform.id} where all {target.bucket.name = '${oci_objectstorage_bucket.feed.name}', any {request.permission = 'OBJECT_CREATE', request.permission = 'OBJECT_INSPECT'}}",
  ]
}

# The database signs in as itself (its resource principal), so no key or password is stored in it.
resource "oci_identity_dynamic_group" "reporting" {
  compartment_id = var.tenancy_ocid
  name           = "agent-platform-reporting"
  description    = "The reporting database"
  matching_rule  = "ALL {resource.id = '${oci_database_autonomous_database.reporting.id}'}"
}

resource "oci_identity_policy" "reporting_feed" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "reporting-database-reads-the-feed"
  description    = "The reporting database may list and read objects in the feed bucket and nothing else"
  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.reporting.name} to read objects in compartment id ${oci_identity_compartment.platform.id} where target.bucket.name = '${oci_objectstorage_bucket.feed.name}'",
  ]
}
