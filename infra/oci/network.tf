# No inbound access at all (principle 4). Hosts sit in a private subnet with no
# public addresses; they reach the internet outbound through the NAT gateway,
# whose address is stable for broker IP allow-lists (decision X8), and reach
# OCI services privately through the service gateway.

resource "oci_core_vcn" "platform" {
  compartment_id = oci_identity_compartment.platform.id
  display_name   = "platform"
  cidr_blocks    = [var.vcn_cidr]
  dns_label      = "platform"
}

# The VCN's default security list allows SSH from anywhere unless replaced.
# Taking it over with no ingress rules closes that door.
resource "oci_core_default_security_list" "default" {
  manage_default_resource_id = oci_core_vcn.platform.default_security_list_id
  display_name               = "default-no-ingress"
}

resource "oci_core_security_list" "egress_only" {
  compartment_id = oci_identity_compartment.platform.id
  vcn_id         = oci_core_vcn.platform.id
  display_name   = "egress-only"

  egress_security_rules {
    description = "Outbound to the internet via NAT (Tailscale, package mirrors, broker APIs)"
    destination = "0.0.0.0/0"
    protocol    = "6"
  }

  egress_security_rules {
    description = "Outbound UDP for Tailscale and DNS"
    destination = "0.0.0.0/0"
    protocol    = "17"
  }
}

resource "oci_core_nat_gateway" "egress" {
  compartment_id = oci_identity_compartment.platform.id
  vcn_id         = oci_core_vcn.platform.id
  display_name   = "egress"
}

data "oci_core_services" "all" {
  filter {
    name   = "name"
    values = ["All .* Services In Oracle Services Network"]
    regex  = true
  }
}

resource "oci_core_service_gateway" "oci_services" {
  compartment_id = oci_identity_compartment.platform.id
  vcn_id         = oci_core_vcn.platform.id
  display_name   = "oci-services"

  services {
    service_id = data.oci_core_services.all.services[0].id
  }
}

resource "oci_core_route_table" "private" {
  compartment_id = oci_identity_compartment.platform.id
  vcn_id         = oci_core_vcn.platform.id
  display_name   = "private"

  route_rules {
    description       = "OCI services, privately"
    destination       = data.oci_core_services.all.services[0].cidr_block
    destination_type  = "SERVICE_CIDR_BLOCK"
    network_entity_id = oci_core_service_gateway.oci_services.id
  }

  route_rules {
    description       = "Internet, outbound only"
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_nat_gateway.egress.id
  }
}

resource "oci_core_subnet" "private" {
  compartment_id             = oci_identity_compartment.platform.id
  vcn_id                     = oci_core_vcn.platform.id
  display_name               = "private"
  cidr_block                 = var.private_subnet_cidr
  dns_label                  = "private"
  prohibit_public_ip_on_vnic = true
  route_table_id             = oci_core_route_table.private.id
  security_list_ids          = [oci_core_security_list.egress_only.id]
}
