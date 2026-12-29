# What the Mac may read so that it knows what Oracle is planning and what changed (decision B306).
# Reads only: maintenance, announcements and the audit log. No content, secret or change. Database
# maintenance needs nothing new, as `inspect autonomous-databases` (audit.tf) already shows it.
resource "oci_identity_policy" "mac_maintenance" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "mac-reads-oracles-maintenance"
  description    = "The Mac may see when Oracle plans maintenance on the platform's machine"
  statements = [
    "Allow group ${oci_identity_group.mac.name} to inspect instance-maintenance-events in compartment id ${oci_identity_compartment.platform.id}",
  ]
}

# Announcements and the audit log belong to the whole tenancy. The audit log says who did what and
# when, across every service, which is the widest thing here.
resource "oci_identity_policy" "mac_notices" {
  compartment_id = var.tenancy_ocid
  name           = "mac-reads-oracles-notices"
  description    = "The Mac may read Oracle's announcements and the record of what changed"
  statements = [
    "Allow group ${oci_identity_group.mac.name} to inspect announcements in tenancy",
    "Allow group ${oci_identity_group.mac.name} to read audit-events in tenancy",
  ]
}
