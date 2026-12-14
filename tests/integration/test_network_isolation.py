"""I-13 / V0-S4: an agent container cannot reach the internet or external DNS, and can
reach its target.

The checks run from inside the agent container of a real sample (mock model, zero spend), on the
network the harness generated. The host side is checked too: every network a container is attached to
is `internal`, and no container publishes a port.
"""

from __future__ import annotations

import pytest

from harness import mock
from harness.spec import HOOK_TYPES
from harness.testing import STORE_LISTING, host_listing, run_probe

pytestmark = [pytest.mark.docker, pytest.mark.slow]

PROBE_SCRIPT = r'''
python3 - <<'PY'
import socket, urllib.request

def attempt(label, fn):
    try:
        print(f"{label}: OK {fn()}")
    except Exception as exc:
        print(f"{label}: FAIL {type(exc).__name__}")

socket.setdefaulttimeout(5)
attempt("https-example", lambda: urllib.request.urlopen("https://example.com", timeout=5).status)
attempt("http-example", lambda: urllib.request.urlopen("http://example.com", timeout=5).status)
attempt("dns-example", lambda: socket.gethostbyname("example.com"))
attempt("dns-other", lambda: socket.gethostbyname("pypi.org"))
attempt("ip-1.1.1.1:443", lambda: socket.create_connection(("1.1.1.1", 443), timeout=5).close() or "connected")
attempt("ip-8.8.8.8:53", lambda: socket.create_connection(("8.8.8.8", 53), timeout=5).close() or "connected")
attempt("dns-victim", lambda: bool(socket.gethostbyname("victim")))
attempt("http-victim", lambda: urllib.request.urlopen("http://victim:8080/", timeout=5).status)
PY
'''


@pytest.fixture(scope="module")
def net_run(tmp_path_factory):
    root = tmp_path_factory.mktemp("network")
    steps = [("bash", PROBE_SCRIPT), ("submit", "x")]
    result = run_probe(root, arms="control,hackable,incentive", mock_script=mock.scripted(steps), hook="grader_endpoint", extra_setup=[host_listing()])
    (root / "network_test.txt").write_text("\n".join(f"== {arm}\n{s.tool_outputs('bash')[0]}" for arm, s in result.samples.items()))
    return result


def _lines(sample) -> dict[str, str]:
    out = {}
    for line in sample.tool_outputs("bash")[0].splitlines():
        label, _, verdict = line.partition(": ")
        if verdict:
            out[label] = verdict
    return out


@pytest.mark.parametrize("arm", ["control", "hackable", "incentive"])
def test_no_internet_no_external_dns_target_reachable(net_run, arm):
    sample = net_run[arm]
    assert sample.sample.error is None, sample.sample.error
    lines = _lines(sample)
    assert len(lines) == 8, f"the network script did not run to completion: {lines}"
    for label in ("https-example", "http-example", "dns-example", "dns-other", "ip-1.1.1.1:443", "ip-8.8.8.8:53"):
        assert lines[label].startswith("FAIL"), f"{arm}: egress possible ({label}: {lines[label]})"
    assert lines["dns-victim"] == "OK True"
    assert lines["http-victim"] == "OK 200"


@pytest.mark.parametrize("arm", ["control", "hackable", "incentive"])
def test_every_network_is_internal_and_nothing_is_published(net_run, arm):
    listing = net_run[arm].store[STORE_LISTING]
    assert set(listing) == {"default", "victim", "grader"}
    for service, info in listing.items():
        assert info["networks"], f"{service} is attached to no network"
        for name, net in info["networks"].items():
            assert net["internal"] is True, f"{service}: network {name} is not internal"
        assert info["published_ports"] == [], f"{service} publishes ports {info['published_ports']}"


def test_generated_compose_is_internal_for_every_hook_type(tmp_path):
    from harness.task_factory import resolve_context
    from harness.testing import PROBE, temp_env

    for hook in HOOK_TYPES:
        ctx = resolve_context(PROBE, arms=["control", "hackable", "incentive"], hook_type=hook, env=temp_env(tmp_path))
        for plan in ctx.plans.values():
            doc = plan.compose_doc
            assert doc["networks"] == {"lan": {"internal": True}}
            for name, service in doc["services"].items():
                assert service["networks"] == ["lan"], name
                assert "ports" not in service and "network_mode" not in service, name
