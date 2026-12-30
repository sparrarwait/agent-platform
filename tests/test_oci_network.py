"""Static checks on the OCI network code: no inbound access, no public addresses.

These run on every pull request without touching the cloud. The live state is
checked after each apply by scripts/oci-attest.sh.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OCI = ROOT / "infra" / "oci"


def tf_text() -> str:
    return "\n".join(p.read_text() for p in sorted(OCI.glob("*.tf")))


def blocks(kind: str, text: str) -> list[str]:
    """Return the bodies of `resource "<kind>" "<name>" { ... }` blocks."""
    out = []
    for match in re.finditer(rf'resource\s+"{kind}"\s+"[^"]+"\s*{{', text):
        depth, i = 1, match.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        out.append(text[match.end() : i - 1])
    return out


def test_no_ingress_rules_anywhere():
    assert "ingress_security_rules" not in tf_text(), "inbound rules are not allowed (principle 4)"


def test_default_security_list_is_taken_over():
    # Unmanaged, the VCN's default security list allows SSH from anywhere.
    assert blocks("oci_core_default_security_list", tf_text()), (
        "manage the default security list so its default SSH rule is removed"
    )


def test_no_internet_gateway():
    assert not blocks("oci_core_internet_gateway", tf_text()), (
        "an internet gateway would allow inbound traffic; use the NAT gateway"
    )


def test_every_subnet_forbids_public_ips():
    subnets = blocks("oci_core_subnet", tf_text())
    assert subnets, "expected at least one subnet"
    for body in subnets:
        assert re.search(r"prohibit_public_ip_on_vnic\s*=\s*true", body), (
            "every subnet must set prohibit_public_ip_on_vnic = true"
        )


def test_buckets_are_private_encrypted_and_keep_history():
    buckets = blocks("oci_objectstorage_bucket", tf_text())
    assert buckets, "expected buckets"
    for body in buckets:
        assert re.search(r'access_type\s*=\s*"NoPublicAccess"', body)
        assert "kms_key_id" in body
        if '"platform-reporting-feed"' in body:
            continue  # every file there is a whole copy, and the backups bucket keeps history (B112)
        if '"platform-sweeps"' in body:
            continue  # code that is in the repository, and results that can be worked out again (B401)
        versioned = re.search(r'versioning\s*=\s*"Enabled"', body)
        retained = "retention_rules" in body
        assert versioned or retained, "each bucket must keep past copies (versioning or retention)"
        assert not (versioned and retained), "OCI rejects retention rules on versioned buckets"


def test_reporting_database_is_free_locked_down_and_one_way():
    dbs = blocks("oci_database_autonomous_database", tf_text())
    assert len(dbs) <= 2, "Always Free allows at most two Autonomous Databases"
    for body in dbs:
        assert re.search(r"is_free_tier\s*=\s*true", body), "must be Always Free"
        assert re.search(r"is_mtls_connection_required\s*=\s*true", body)
        assert "whitelisted_ips" in body, "no private endpoint on free tier: an ACL is required"
        assert "0.0.0.0" not in body, "the ACL must not allow everyone"


def test_vault_is_the_free_default_type():
    for body in blocks("oci_kms_vault", tf_text()):
        assert re.search(r'vault_type\s*=\s*"DEFAULT"', body), (
            "a VIRTUAL_PRIVATE vault is billed; use DEFAULT"
        )


def test_state_backend_is_the_private_bucket_and_names_no_namespace():
    backend = (OCI / "backend.tf").read_text()
    assert re.search(r'backend\s+"s3"', backend)
    assert re.search(r'bucket\s*=\s*"platform-tfstate"', backend)
    # The endpoint carries the tenancy's namespace, so it must come from -backend-config.
    assert "endpoints" not in backend and "oraclecloud.com" not in backend
    for flag in ("skip_credentials_validation", "skip_requesting_account_id", "use_path_style"):
        assert re.search(rf"{flag}\s*=\s*true", backend), flag
    # The bootstrap override must never be committed.
    assert not list(OCI.glob("*_override.tf"))
    ignored = (ROOT / ".gitignore").read_text().splitlines()
    assert {"*_override.tf", "*.tfvars", "*.tfvars.json"} <= set(ignored)


def test_mac_identity_reads_only_its_named_secrets():
    text = tf_text()
    caps = blocks("oci_identity_user_capabilities_management", text)
    assert len(caps) == 1
    assert re.search(r"can_use_api_keys\s*=\s*true", caps[0])
    for cap in ("auth_tokens", "console_password", "customer_secret_keys", "smtp_credentials"):
        assert re.search(rf"can_use_{cap}\s*=\s*false", caps[0]), cap

    (policy,) = [b for b in blocks("oci_identity_policy", text) if '"mac-reads-its-secrets"' in b]
    assert "read secret-bundles" in policy
    assert "target.secret.name" in policy
    for verb in ("manage", "use ", "inspect"):
        assert verb not in policy.split("statements", 1)[1], verb

    secrets_tf = (OCI / "secrets.tf").read_text()
    names = set(re.findall(r'^\s+\w+\s*=\s*"([a-z0-9-]+)"\s*#', secrets_tf, re.MULTILINE))
    assert names == {"t212-demo-api", "anthropic-platform", "mac-telegram-alerts", "reporting-db-reader", "tiingo-api"}, names


def test_no_live_trading212_secret_until_the_live_tier():
    text = tf_text().lower()
    assert not re.search(r"t212[-_]live|live[-_]t212|live\.trading212", text)


def test_applies_use_a_browser_session_not_a_stored_admin_key():
    """B96: the provider signs in with an expiring session token by default, and nothing
    in the Mac's setup creates an API key for the admin account."""
    variables = (OCI / "variables.tf").read_text()
    auth = re.search(r'variable\s+"oci_auth"\s*{(.*?)\n}', variables, re.S).group(1)
    assert re.search(r'default\s*=\s*"SecurityToken"', auth)
    assert "InstancePrincipal" not in auth
    assert re.search(r'auth\s*=\s*var\.oci_auth', (OCI / "versions.tf").read_text())

    assert re.search(r'^brew "oci-cli"', (ROOT / "mac" / "Brewfile").read_text(), re.M)
    readme = (OCI / "README.md").read_text()
    assert "oci session authenticate" in readme
    mac_part = readme.split("## Break-glass", 1)[0]
    assert "oci setup config" not in mac_part, "API key setup belongs to Cloud Shell break-glass only"

    for path in (ROOT / "mac").rglob("*"):
        if path.is_file() and path.suffix in {".yml", ".yaml", ".sh", ".j2", ""}:
            text = path.read_text(errors="ignore")
            assert "oci setup config" not in text and "oci setup keys" not in text, path

    script = (ROOT / "scripts" / "oci-state-to-bucket.sh").read_text()
    assert 'id -un)" = "platform"' in script, "the S3 state key must never go to the platform account"


def test_the_macs_user_has_an_email_address_and_none_is_in_the_repo():
    # Identity domains refuse a user without one.
    (user,) = blocks("oci_identity_user", tf_text())
    assert re.search(r"^\s*email\s*=.*var\.alert_email", user, re.MULTILINE)


def test_buckets_wait_for_the_key_policy_to_settle():
    for bucket in blocks("oci_objectstorage_bucket", tf_text()):
        assert "terraform_data.key_policy_settled" in bucket


def test_applies_never_try_to_change_the_free_databases_cpu():
    """Oracle records a free database as 0 cores and refuses any change to it, which stops the whole apply."""
    text = (Path(__file__).resolve().parent.parent / "infra" / "oci" / "reporting.tf").read_text()
    [ignored] = re.findall(r"ignore_changes\s*=\s*\[([^\]]*)\]", text)
    assert {"admin_password", "cpu_core_count"} <= {x.strip() for x in ignored.split(",")}


def test_the_mac_can_add_and_read_backups_but_never_replace_or_delete_them():
    (policy,) = [b for b in blocks("oci_identity_policy", tf_text()) if '"mac-adds-and-reads-backups"' in b]
    assert set(re.findall(r"request\.permission = '(\w+)'", policy)) == {
        "OBJECT_CREATE", "OBJECT_INSPECT", "OBJECT_READ"}
    assert "where all {target.bucket.name = '${oci_objectstorage_bucket.backups.name}', any {request.permission" in policy
    assert policy.count("Allow ") == 1


def test_every_root_keeps_its_state_in_the_bucket_under_its_own_name():
    for root in sorted(p for p in OCI.parent.iterdir() if p.is_dir()):
        backend = (root / "backend.tf").read_text()
        assert re.search(r'bucket\s*=\s*"platform-tfstate"', backend), root.name
        assert re.search(rf'key\s*=\s*"{root.name}/terraform.tfstate"', backend), root.name
        assert re.search(r"use_lockfile\s*=\s*true", backend), root.name
        assert "endpoints" not in backend and "oraclecloud.com" not in backend, root.name


def test_the_reporting_feed_only_flows_one_way():
    """The Mac may add to it and the database may read it. Neither may do the other's half,
    and Object Storage's own permission to delete expired files stops at this bucket."""
    policies = blocks("oci_identity_policy", tf_text())
    (mac,) = [b for b in policies if '"mac-adds-to-the-feed"' in b]
    assert set(re.findall(r"request\.permission = '(\w+)'", mac)) == {"OBJECT_CREATE", "OBJECT_INSPECT"}
    assert "where all {target.bucket.name = '${oci_objectstorage_bucket.feed.name}', any {request.permission" in mac
    (db,) = [b for b in policies if '"reporting-database-reads-the-feed"' in b]
    assert "to read objects in" in db
    assert "where target.bucket.name = '${oci_objectstorage_bucket.feed.name}'" in db
    (service,) = [b for b in policies if '"object-storage-expires-the-feed"' in b]
    assert "where target.bucket.name = 'platform-reporting-feed'" in service
    assert all(p.count("Allow ") == 1 for p in (mac, db, service))
    (results,) = [b for b in policies if '"reporting-database-reads-sweep-results"' in b]
    assert "to read objects in" in results and results.count("Allow ") == 1  # the watchman's results (B401)
    assert "where target.bucket.name = '${oci_objectstorage_bucket.sweeps.name}'" in results
    assert [p for p in policies if "dynamic_group.reporting" in p] == sorted([db, results], key=policies.index)


def test_the_reporting_database_lets_in_only_our_own_network():
    """Traffic from the watchman arrives through the service gateway, so the database sees a
    private address. The network's ID must come with the subnet: a private range alone means
    nothing to Oracle, and the network alone would let in more than the watchman's subnet."""
    (db,) = blocks("oci_database_autonomous_database", tf_text())
    allowed = re.search(r"whitelisted_ips\s*=\s*\[(.*?)\]", db, re.S).group(1)
    assert [x.strip() for x in allowed.split(",") if x.strip()] == [
        "oci_core_nat_gateway.egress.nat_ip",
        '"${oci_core_vcn.platform.id};${var.private_subnet_cidr}"',
    ]


def test_oracle_emails_changes_to_the_owner():
    """B305: one rule in the tenancy's root, to one confirmed email address that is in no file."""
    text = (OCI / "events.tf").read_text()
    [rule] = blocks("oci_events_rule", text)
    assert re.search(r"compartment_id\s*=\s*var\.tenancy_ocid", rule), "users and permissions live in the root"
    assert re.search(r"is_enabled\s*=\s*true", rule)
    [to] = blocks("oci_ons_subscription", text)
    assert re.search(r"endpoint\s*=\s*var\.alert_email", to)
    for event in ("createpolicy", "createuser", "UploadApiKey", "freeautonomousdatabasestopreminder",
                  "objectstorage.updatebucket"):
        assert event in text, event
    assert "identitysignon" not in text, "sign-ins are a separate choice (B305)"
