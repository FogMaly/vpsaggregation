import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "validate_network_resilience.py"
SPEC = importlib.util.spec_from_file_location("network_resilience", SCRIPT)
assert SPEC and SPEC.loader
network_resilience = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = network_resilience
SPEC.loader.exec_module(network_resilience)


def parse_env(path: Path):
    values = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#"):
            key, value = line.split("=", 1)
            values[key] = value
    return values


class NetworkResilienceTests(unittest.TestCase):
    def test_default_is_no_network_dry_run(self):
        completed = subprocess.run(
            [sys.executable, str(SCRIPT)],
            check=True,
            capture_output=True,
            text=True,
            env={**os.environ, "http_proxy": "http://127.0.0.1:1"},
        )
        report = json.loads(completed.stdout)
        self.assertEqual(report["mode"], "dry-run")
        self.assertFalse(report["network_opened"])
        self.assertEqual(report["production_mutations"], 0)

    def test_node_loss_falls_back_on_loopback(self):
        report = network_resilience.run_loopback_validation(
            profile="S",
            scenario="node-loss",
            requests=80,
            concurrency=8,
            payload_bytes=128,
            timeout_seconds=1.0,
        )
        self.assertTrue(report["accepted"])
        self.assertEqual(report["success_rate"], 1.0)
        self.assertGreater(report["injected_failures"], 0)
        self.assertGreater(report["fallback_operations"], 0)
        self.assertTrue(
            all(address.startswith("127.0.0.1:") for address in report["bound_addresses"])
        )

    def test_derp_map_has_three_regions_and_two_nodes_each(self):
        path = ROOT / "deploy" / "relay" / "derp-map.example.json"
        derp_map = json.loads(path.read_text(encoding="utf-8"))
        regions = derp_map["regions"]
        self.assertEqual(len(regions), 3)
        self.assertEqual(
            {region["regioncode"] for region in regions.values()},
            {"vpsagg-tokyo", "vpsagg-frankfurt", "vpsagg-america"},
        )
        names = []
        for region_id, region in regions.items():
            self.assertEqual(region["regionid"], int(region_id))
            self.assertGreaterEqual(len(region["nodes"]), 2)
            for node in region["nodes"]:
                self.assertEqual(node["regionid"], int(region_id))
                self.assertEqual(node["derpport"], 443)
                self.assertEqual(node["stunport"], 3478)
                names.append(node["name"])
        self.assertEqual(len(names), len(set(names)))

    def test_relay_env_examples_cover_every_map_node(self):
        map_path = ROOT / "deploy" / "relay" / "derp-map.example.json"
        derp_map = json.loads(map_path.read_text(encoding="utf-8"))
        host_to_region = {}
        for region in derp_map["regions"].values():
            for node in region["nodes"]:
                host_to_region[node["hostname"]] = region["regioncode"]

        env_paths = sorted((ROOT / "deploy" / "relay" / "nodes").glob("*.env.example"))
        self.assertEqual(len(env_paths), 6)
        seen_projects = set()
        for env_path in env_paths:
            values = parse_env(env_path)
            hostname = values["DERP_HOSTNAME"]
            self.assertIn(hostname, host_to_region)
            self.assertEqual(values["DERPPROBE_REGION"], host_to_region[hostname])
            self.assertNotIn(values["COMPOSE_PROJECT_NAME"], seen_projects)
            seen_projects.add(values["COMPOSE_PROJECT_NAME"])
        self.assertEqual(set(host_to_region), {parse_env(path)["DERP_HOSTNAME"] for path in env_paths})

    def test_gateway_pair_advertises_same_routes_with_distinct_identity(self):
        nodes = ROOT / "deploy" / "site-gateway" / "nodes"
        first = parse_env(nodes / "site-a-gw1.env.example")
        second = parse_env(nodes / "site-a-gw2.env.example")
        self.assertEqual(first["SITE_ROUTES"], second["SITE_ROUTES"])
        self.assertNotEqual(first["GATEWAY_HOSTNAME"], second["GATEWAY_HOSTNAME"])
        self.assertNotEqual(first["COMPOSE_PROJECT_NAME"], second["COMPOSE_PROJECT_NAME"])

    def test_templates_do_not_embed_secret_material(self):
        forbidden = ("-----BEGIN PRIVATE KEY-----", "tskey-auth-", "tskey-client-")
        for directory in (ROOT / "deploy" / "relay", ROOT / "deploy" / "site-gateway"):
            for path in directory.rglob("*"):
                if not path.is_file():
                    continue
                content = path.read_text(encoding="utf-8")
                for marker in forbidden:
                    self.assertNotIn(marker, content, path)


if __name__ == "__main__":
    unittest.main()
