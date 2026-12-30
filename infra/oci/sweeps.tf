# The strategy sweeps on the watchman (decision B401). The watchman reads the prices and the
# questions from the reporting feed, never the journal copies beside them, and writes its results
# to a bucket of their own, which the database reads. Nothing passes through the Mac.

resource "oci_objectstorage_bucket" "sweeps" {
  compartment_id = oci_identity_compartment.platform.id
  namespace      = data.oci_objectstorage_namespace.this.namespace
  name           = "platform-sweeps"
  access_type    = "NoPublicAccess"
  versioning     = "Disabled"
  kms_key_id     = oci_kms_key.master.id
  storage_tier   = "Standard"

  depends_on = [terraform_data.key_policy_settled]
}

# The test code, which the watchman fetches at its first boot and checks against the hash it was
# built with. A change to it rebuilds the watchman.
resource "oci_objectstorage_object" "sweeps_code" {
  for_each = {
    "watchman_sweeps.py" = "${path.module}/../../src/agent_platform/host/watchman_sweeps.py"
    "backtest.py"        = "${path.module}/../../src/agent_platform/investment/backtest.py"
  }
  namespace = data.oci_objectstorage_namespace.this.namespace
  bucket    = oci_objectstorage_bucket.sweeps.name
  object    = "code/${each.key}"
  content   = file(each.value)
}

resource "oci_identity_policy" "sweeps_lifecycle" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "object-storage-expires-sweep-results"
  description    = "Lets Object Storage delete old sweep results, and nowhere else"
  statements = [
    "Allow service objectstorage-${var.region} to manage object-family in compartment id ${oci_identity_compartment.platform.id} where target.bucket.name = 'platform-sweeps'",
  ]
}

resource "terraform_data" "sweeps_policy_settled" {
  triggers_replace = oci_identity_policy.sweeps_lifecycle.id

  provisioner "local-exec" {
    command = "sleep 60"
  }
}

resource "oci_objectstorage_object_lifecycle_policy" "sweeps" {
  # Long enough for the database to read them, and no more: space is limited.
  namespace = data.oci_objectstorage_namespace.this.namespace
  bucket    = oci_objectstorage_bucket.sweeps.name

  rules {
    name        = "delete-after-14-days"
    action      = "DELETE"
    is_enabled  = true
    target      = "objects"
    time_amount = 14
    time_unit   = "DAYS"

    object_name_filter {
      inclusion_prefixes = ["results/"]
    }
  }

  depends_on = [terraform_data.sweeps_policy_settled]
}

resource "oci_identity_policy" "watchman_sweeps" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "watchman-runs-sweeps"
  description    = "The watchman may read prices and questions, and add sweep results"
  statements = [
    # Listing names is allowed for the whole feed; reading only these two folders of it.
    "Allow dynamic-group ${oci_identity_dynamic_group.watchman.name} to inspect objects in compartment id ${oci_identity_compartment.platform.id} where target.bucket.name = '${oci_objectstorage_bucket.feed.name}'",
    "Allow dynamic-group ${oci_identity_dynamic_group.watchman.name} to read objects in compartment id ${oci_identity_compartment.platform.id} where all {target.bucket.name = '${oci_objectstorage_bucket.feed.name}', any {target.object.name = 'prices/*', target.object.name = 'questions/*'}}",
    "Allow dynamic-group ${oci_identity_dynamic_group.watchman.name} to read objects in compartment id ${oci_identity_compartment.platform.id} where all {target.bucket.name = '${oci_objectstorage_bucket.sweeps.name}', target.object.name = 'code/*'}",
    "Allow dynamic-group ${oci_identity_dynamic_group.watchman.name} to manage objects in compartment id ${oci_identity_compartment.platform.id} where all {target.bucket.name = '${oci_objectstorage_bucket.sweeps.name}', any {request.permission = 'OBJECT_CREATE', request.permission = 'OBJECT_OVERWRITE', request.permission = 'OBJECT_INSPECT'}}",
  ]
}

resource "oci_identity_policy" "reporting_sweeps" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "reporting-database-reads-sweep-results"
  description    = "The reporting database may list and read the watchman's sweep results"
  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.reporting.name} to read objects in compartment id ${oci_identity_compartment.platform.id} where target.bucket.name = '${oci_objectstorage_bucket.sweeps.name}'",
  ]
}
