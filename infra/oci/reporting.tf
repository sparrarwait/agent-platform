# Reporting copy of the investment journal (requirement from the investment
# design, decision B35). The Mac's SQLite journal stays the record; this is a
# one-way nightly copy for the APEX dashboard, Oracle Graph and OML. It is never
# written back from and is never on the order path.
#
# Always Free limits: 2 databases per tenancy, home region only, 20 GB, about
# 30 sessions, stopped after 7 idle days (the nightly push prevents that),
# reclaimed after 90 cumulative days stopped. No private endpoint is possible,
# so access is restricted with an access control list instead.

resource "oci_database_autonomous_database" "reporting" {
  compartment_id = oci_identity_compartment.platform.id
  display_name   = "platform-reporting"
  db_name        = "platformrpt"

  is_free_tier = true
  db_version   = "26ai"
  db_workload  = "OLTP" # Transaction Processing: includes APEX, Graph and OML

  cpu_core_count           = 1
  data_storage_size_in_tbs = 1
  is_auto_scaling_enabled  = false

  admin_password = var.reporting_admin_password

  # Only the watchman's subnet and the platform's NAT address may connect (B38, B141).
  # The watchman reaches Oracle's own services through the service gateway, so the database
  # sees its private address in our network and never the NAT address.
  # ACLs also cover APEX, Database Actions, Graph Studio and OML Notebooks.
  whitelisted_ips = [
    oci_core_nat_gateway.egress.nat_ip,
    "${oci_core_vcn.platform.id};${var.private_subnet_cidr}",
  ]
  is_mtls_connection_required = true

  lifecycle {
    # Oracle records a free database as 0 CPU cores whatever was asked for, and refuses any
    # attempt to change it ("not supported in an Always Free Autonomous AI Database").
    ignore_changes = [admin_password, cpu_core_count]
  }
}
