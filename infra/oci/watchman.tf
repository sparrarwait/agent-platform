# The watchman: the platform's one OCI host (decisions B1, B9, B32).
# - Joins the tailnet as tag:watchman; no public IP, no inbound rules.
# - Two single-purpose egress proxies, bound to its tailnet address only:
#     3128 broker:    Trading 212 API hostnames only (execution agent's calls)
#     3129 reporting: the reporting database's hostnames only (nightly push)
#   Outbound traffic leaves through the NAT gateway's fixed address, which the
#   broker keys allow-list. Traffic to Oracle's own services, the reporting
#   database included, takes the service gateway instead (B141).
# - Node metrics on 9100, and the Mac's dead-man's switch on 9101 (B45):
#   alerts to Telegram on silence, failed attestation or a journal going backwards.
# Uses the whole Always Free Arm allowance: 2 OCPU, 12 GB.

data "oci_identity_availability_domains" "ads" {
  compartment_id = var.tenancy_ocid
}

data "oci_core_images" "ubuntu_arm" {
  compartment_id           = oci_identity_compartment.platform.id
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = "VM.Standard.A1.Flex"
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}

resource "oci_core_instance" "watchman" {
  compartment_id      = oci_identity_compartment.platform.id
  availability_domain = data.oci_identity_availability_domains.ads.availability_domains[var.watchman_ad_index].name
  display_name        = "watchman"
  shape               = "VM.Standard.A1.Flex"

  shape_config {
    ocpus         = 2
    memory_in_gbs = 12
  }

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu_arm.images[0].id
    boot_volume_size_in_gbs = 50
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.private.id
    assign_public_ip = false
    hostname_label   = "watchman"
  }

  instance_options {
    are_legacy_imds_endpoints_disabled = true
  }

  is_pv_encryption_in_transit_enabled = true

  # The first boot fetches the sweeps' code (B401), so the code is uploaded first. The right to read
  # it can't be: that names this machine. The boot waits for it, as for the Tailscale key.
  depends_on = [oci_objectstorage_object.sweeps_code]

  # Break-glass commands arrive through the Oracle Cloud Agent, which polls
  # OCI outbound: no SSH, no inbound rule, every command audited (B58).
  agent_config {
    plugins_config {
      name          = "Compute Instance Run Command"
      desired_state = "ENABLED"
    }
  }

  metadata = {
    # Compressed because Oracle allows 32 KB, and cloud-init unpacks it itself.
    user_data = base64gzip(templatefile("${path.module}/watchman/cloud-init.yaml.tftpl", {
      vault_id             = oci_kms_vault.platform.id
      tailscale_secret     = local.tailscale_authkey_secret_name
      squid_conf           = file("${path.module}/watchman/squid.conf")
      broker_domains       = file("${path.module}/watchman/broker-domains.txt")
      oci_cli_requirements = file("${path.module}/watchman/oci-cli.txt")
      # Port 3129 reaches exactly this database's APEX host, never every database in
      # the region (the platform's own copy arrives by bucket, B111, so no SQL*Net).
      reporting_domains      = "${split("/", oci_database_autonomous_database.reporting.connection_urls[0].apex_url)[2]}\n"
      ts_proxy_bind_script   = file("${path.module}/watchman/bind-to-tailnet.sh")
      heartbeat_py           = file("${path.module}/../../src/agent_platform/heartbeat.py")
      check_py               = file("${path.module}/../../src/agent_platform/host/watchman_check.py")
      check_unit             = file("${path.module}/watchman/watchman-check.service")
      check_timer            = file("${path.module}/watchman/watchman-check.timer")
      sweeps_py_sha          = sha256(file("${path.module}/../../src/agent_platform/host/watchman_sweeps.py"))
      backtest_py_sha        = sha256(file("${path.module}/../../src/agent_platform/investment/backtest.py"))
      sweeps_requirements    = file("${path.module}/watchman/sweeps.txt")
      sweeps_run_unit        = file("${path.module}/watchman/sweeps-run.service")
      sweeps_run_timer       = file("${path.module}/watchman/sweeps-run.timer")
      sweeps_sync_unit       = file("${path.module}/watchman/sweeps-sync.service")
      sweeps_sync_timer      = file("${path.module}/watchman/sweeps-sync.timer")
      restart_conf           = file("${path.module}/watchman/restart-when-needed.conf")
      sysctl_conf            = file("${path.module}/watchman/kernel.conf")
      modules_conf           = file("${path.module}/watchman/unused-modules.conf")
      heartbeat_unit         = file("${path.module}/watchman/heartbeat.service")
      heartbeat_secrets_unit = file("${path.module}/watchman/heartbeat-secrets.service")
      fetch_telegram_script  = file("${path.module}/watchman/fetch-telegram-secret.sh")
    }))
  }

  lifecycle {
    # A newer image or edited cloud-init should not silently rebuild the host.
    # Rebuild deliberately with: tofu apply -replace=oci_core_instance.watchman
    ignore_changes = [source_details[0].source_id, metadata["user_data"]]
  }
}

# The watchman reads only its own Tailscale auth key from Vault, using its
# instance identity: no key file on the host.
locals {
  tailscale_authkey_secret_name = "tailscale-watchman-authkey"
  telegram_secret_name          = "telegram-alerts"
}

resource "oci_identity_dynamic_group" "watchman" {
  compartment_id = var.tenancy_ocid
  name           = "agent-platform-watchman"
  description    = "The watchman instance"
  matching_rule  = "ALL {instance.id = '${oci_core_instance.watchman.id}'}"
}

resource "oci_identity_policy" "watchman" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "watchman-reads-its-secrets"
  description    = "The watchman may read its two secrets and run commands sent to it"
  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.watchman.name} to read secret-bundles in compartment id ${oci_identity_compartment.platform.id} where target.secret.name = '${local.tailscale_authkey_secret_name}'",
    "Allow dynamic-group ${oci_identity_dynamic_group.watchman.name} to read secret-bundles in compartment id ${oci_identity_compartment.platform.id} where target.secret.name = '${local.telegram_secret_name}'",
    # Lets the agent fetch Run Command requests addressed to it and post results.
    "Allow dynamic-group ${oci_identity_dynamic_group.watchman.name} to use instance-agent-command-execution-family in compartment id ${oci_identity_compartment.platform.id} where request.instance.id = target.instance.id",
  ]
}
