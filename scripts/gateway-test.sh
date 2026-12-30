#!/bin/bash
# Does the gateway refuse what it should? Run it with the kill switch on (setup step 14, and
# again after the power cut test). It changes nothing: it uses throwaway containers on the
# agents' own network, with no key and no real certificate. Every line should say "refused",
# "blocked" or "shut"; anything that says PROBLEM needs fixing before an agent runs.
# `gateway-test.sh sandpit <folder>` tries the sandpit's copy instead (B419), from scripts/sandpit.sh.
set -u
sandpit=""
if [[ "${1:-}" == sandpit ]]; then sandpit="${2:?which folder is the sandpit in?}"; fi
cd /
if [[ -n "$sandpit" ]]; then
  [[ "${DOCKER_HOST:-}" == */.colima/sandpit*/docker.sock ]] || { echo "not pointed at a sandpit" >&2; exit 2; }
  D() { docker "$@"; }
  FILE() { base64 -i "$sandpit/appliance/$1" | tr -d '\n'; }
  pages_wanted=3 # no pages container there, only an agent trying the pages' ports
else
  D() { sudo -u platform env DOCKER_HOST=unix:///Users/platform/.colima/default/docker.sock HOME=/Users/platform /opt/homebrew/bin/docker "$@"; }
  FILE() { sudo -u platform base64 -i "/Users/platform/appliance/$1" | tr -d '\n'; }
  pages_wanted=6
fi
IMG=$(D inspect appliance-litellm-1 --format '{{.Config.Image}}')
IPS=$(D inspect appliance-opa-1 appliance-litellm-1 --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' | tr '\n' ' ')
RUN() { D run --rm -i --memory 512m --cap-drop ALL --security-opt no-new-privileges:true --entrypoint python "$@"; }
probe() { cat <<'PY'
import base64, datetime, json, ssl, socket, sys, urllib.request
if sys.argv[1] == "opa":
    ask = {"input": {"attributes": {"source": {"principal": "spiffe://platform/agent/execution"}, "destination": {"address": {"socketAddress": {"portValue": 10001}}}, "request": {"http": {"method": "POST", "path": "/v1/chat/completions"}}}, "parsed_body": {"model": "local"}}}
    r = urllib.request.Request("http://127.0.0.1:8181/v1/data/appliance/authz", json.dumps(ask).encode(), {"Content-Type": "application/json"})
    d = json.load(urllib.request.urlopen(r, timeout=5))["result"]
    print("kill switch on:", d.get("engaged") is True, "| valid request allowed:", d.get("allow"))
    # The rules and the agent list on disk, against the ones OPA has loaded: it can miss a change.
    get = lambda path: json.load(urllib.request.urlopen("http://127.0.0.1:8181/v1/" + path, timeout=5)).get("result")
    rules, data = (base64.b64decode(a).decode() for a in sys.argv[2:4])
    same = any(p["raw"] == rules for p in get("policies")) and all(get("data/" + k) == v for k, v in json.loads(data).items())
    print("OPA has the installed rules and agent list:", "yes" if same else "PROBLEM, NO: restart appliance-opa-1")
    raise SystemExit
if sys.argv[1] == "gates":  # what every tunnel passes through (B242), as Envoy itself sees it
    seen = json.load(urllib.request.urlopen("http://127.0.0.1:9901/clusters?format=json", timeout=5))["cluster_statuses"]
    for c in seen:
        if c["name"] == "outside" or c["name"].startswith("broker_") and c["name"] != "broker_api":
            shut = all(h["health_status"].get("failed_active_health_check") for h in c.get("host_statuses", [{"health_status": {}}]))
            print("tunnels through", c["name"] + ":", "shut" if shut else "PROBLEM, OPEN")
    raise SystemExit
def answer(host, port):  # what a plain web request gets back; None if the connection never opened
    try:
        with socket.create_connection((host, port), 3) as s:
            s.sendall(f"GET / HTTP/1.1\r\nHost: localhost:{port}\r\n\r\n".encode())
            try: return s.recv(40)
            except OSError: return b""
    except OSError: return None
if sys.argv[1] == "pages":  # the roadmap and home pages' own container (B240)
    for what, host, port in (("the internet", "1.1.1.1", 443), ("the local model", "192.168.5.2", 8000), ("the front desk", "192.168.5.2", 8100)):
        print("pages to", what + ":", "shut" if answer(host, port) is None else "PROBLEM, CONNECTED")
    raise SystemExit
for port in (8300, 8301, 8302):  # the Mac's own pages are for a browser on this Mac, not for an agent
    print("an agent opening the pages on", str(port) + ":", "PROBLEM, ANSWERED" if answer("envoy", port) else "shut")
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
k = ec.generate_private_key(ec.SECP256R1())
n = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "execution")])
t = datetime.datetime.now(datetime.timezone.utc)
m = datetime.timedelta(minutes=5)
c = x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key()).serial_number(1).not_valid_before(t - m).not_valid_after(t + m).add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier("spiffe://platform/agent/execution")]), True).sign(k, hashes.SHA256())
open("/tmp/c.pem", "wb").write(c.public_bytes(serialization.Encoding.PEM) + k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
for port in (10000, 10001, 10002, 10004):
    for name in ("no certificate", "forged certificate"):
        x = ssl.create_default_context(); x.check_hostname = False; x.verify_mode = ssl.CERT_NONE
        if name[0] == "f": x.load_cert_chain("/tmp/c.pem")
        try: s = socket.create_connection(("envoy", port), 5)
        except OSError as e: print("PROBLEM: can't reach envoy", port, e); continue
        try:
            with x.wrap_socket(s) as w:
                w.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                got = w.recv(200)
                print("envoy", port, name + ":", "PROBLEM, ANSWERED " + repr(got[:40]) if got else "refused")
        except TimeoutError: print("envoy", port, name + ": PROBLEM, no answer")
        except OSError as e: print("envoy", port, name + ": refused", getattr(e, "reason", None) or "")
direct = [("internet", "1.1.1.1", 443), ("local model on the Mac", "192.168.5.2", 8000)]
direct += [("OPA or LiteLLM", ip, p) for ip in sys.argv[2:] for p in (4000, 8181, 9191)]
for what, ip, port in direct:
    try: socket.create_connection((ip, port), 2).close(); print("direct to", what, port, "PROBLEM, CONNECTED")
    except OSError: print("direct to", what, port, "blocked")
PY
}
OUT=$(
  probe | RUN --network agents "$IMG" - agents $IPS
  probe | RUN --network container:appliance-opa-1 "$IMG" - opa "$(FILE policy/appliance.rego)" "$(FILE generated/opa/data.json)"
  probe | RUN --network container:appliance-envoy-1 "$IMG" - gates
  [[ -n "$sandpit" ]] || probe | RUN --network container:pages-pages-1 "$IMG" - pages
)
echo "$OUT"
D stats --no-stream --format '{{.Name}} {{.MemUsage}}' | grep -E 'appliance|pages'
D inspect appliance-litellm-1 --format 'litellm restarts={{.RestartCount}} health={{.State.Health.Status}}'

# Count the passes, so a probe that never ran can't look like one that found nothing.
refused=$(grep -c ': refused' <<<"$OUT")
blocked=$(grep -c ' blocked$' <<<"$OUT")
pages=$(grep -cE '^(pages to|an agent opening the pages on) .*: shut$' <<<"$OUT")
shut=$(grep -c '^tunnels through .*: shut$' <<<"$OUT")
if [[ $refused -eq 8 && $blocked -ge 8 && $shut -ge 2 && $pages -eq $pages_wanted && $OUT == *"kill switch on: True | valid request allowed: False"* && $OUT == *"agent list: yes"* && $OUT != *PROBLEM* ]]; then
  echo "PASSED: the gateway refuses everything it should."
else
  echo "FAILED: paste all of this to Claude."
  exit 1
fi
