#!/usr/bin/env python3
"""Compare upstream and custom images in an isolated kind cluster.

Run after build.sh with LICENSE_FILE set. Requires kind, Helm 3, kubectl,
Java, and javac. The complete run deletes its cluster unless --keep-cluster
is supplied; individual phases target an already prepared test cluster.
"""

import json
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

ARTIFACTS = Path(os.environ.get("ARTIFACTS_DIR", "artifacts"))
KUBECONFIG = os.environ.get("KUBECONFIG", str(ARTIFACTS / "kubeconfig"))
VARIANTS = ["baseline", "ubi-9", "scratch"]
KUBECTL = ["kubectl", "--kubeconfig", KUBECONFIG]
KIND = os.environ.get("KIND_BIN", shutil.which("kind") or str(ARTIFACTS / "kind"))
CLUSTER = "custom-operator-images"


def kubectl(*args, payload=None):
    return subprocess.check_output(
        KUBECTL + list(args), input=payload, text=True, timeout=180
    )


def resource(kind, variant, name="application-smoke"):
    return json.loads(kubectl("get", kind, name, "-n", variant + "-smoke", "-o", "json"))


def wait_for(kind, variant, name, predicate, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        obj = resource(kind, variant, name)
        if predicate(obj):
            return obj
        time.sleep(2)
    raise AssertionError(f"{variant}: {kind}/{name} did not reach expected state")


def setup():
    license_path = os.environ.get("LICENSE_FILE")
    if not license_path:
        raise RuntimeError("Set LICENSE_FILE to a local Hazelcast Enterprise license file")
    license_value = Path(license_path).read_text().strip()
    assert license_value, "License file is empty"
    existing = subprocess.check_output([KIND, "get", "clusters"], text=True).splitlines()
    assert CLUSTER not in existing, "The test cluster already exists; use an individual phase or delete it explicitly"
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    subprocess.run([KIND, "create", "cluster", "--name", CLUSTER,
                    "--image", "kindest/node:v1.34.0", "--kubeconfig", KUBECONFIG,
                    "--wait", "90s"], check=True)
    images = [f"custom/{name}:5.20.0-{variant}"
              for name in ["platform-operator-agent", "hazelcast-platform-operator"]
              for variant in ["ubi-9", "scratch"]]
    images += ["hazelcast/platform-operator-agent:5.20.0",
               "hazelcast/hazelcast-platform-operator:5.20.0",
               "hazelcast/hazelcast-enterprise:5.7.1"]
    for image in images[-3:]:
        subprocess.run(["docker", "pull", "--platform", os.environ.get("PLATFORM", "linux/arm64"), image], check=True)
    archive = str(ARTIFACTS / "kubernetes-images.tar")
    subprocess.run(["docker", "image", "save", "--platform", os.environ.get("PLATFORM", "linux/arm64"),
                    "-o", archive, *images], check=True)
    subprocess.run([KIND, "load", "image-archive", "--name", CLUSTER, archive], check=True)
    Path(archive).unlink()
    subprocess.run([
        "helm", "install", "prototype", "hazelcast-platform-operator",
        "--repo", "https://hazelcast-charts.s3.amazonaws.com/", "--version", "5.20.0",
        "--namespace", "operator-system", "--create-namespace", "--kubeconfig", KUBECONFIG,
        "--set", "webhook.enabled=false", "--set", "phoneHomeEnabled=false",
        "--set", "resources.limits.memory=600Mi", "--set", "resources.limits.cpu=1000m",
        "--wait", "--timeout", "120s",
    ], check=True)
    base = json.loads(kubectl("get", "deployment", "prototype-hazelcast-platform-operator",
                             "-n", "operator-system", "-o", "json"))
    kubectl("scale", "deployment", "prototype-hazelcast-platform-operator",
            "-n", "operator-system", "--replicas=0")
    for variant in VARIANTS:
        ns = variant + "-smoke"
        kubectl("create", "namespace", ns)
        deployment = json.loads(json.dumps(base))
        deployment["metadata"] = {"name": "runtime-" + variant, "namespace": "operator-system"}
        deployment.pop("status", None)
        deployment["spec"]["selector"]["matchLabels"] = {"runtime-test": variant}
        deployment["spec"]["template"]["metadata"] = {"labels": {"runtime-test": variant}}
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        if variant != "baseline":
            container["image"] = f"custom/hazelcast-platform-operator:5.20.0-{variant}"
        for entry in container["env"]:
            if entry["name"] == "WATCHED_NAMESPACES":
                entry["value"] = ns
        kubectl("apply", "-f", "-", payload=json.dumps(deployment))
        # The license is passed over stdin; it is never written into report files.
        secret = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                  "metadata": {"name": "test-license", "namespace": ns},
                  "stringData": {"license-key": license_value}}
        kubectl("apply", "-f", "-", payload=json.dumps(secret))
        config = {"apiVersion": "v1", "kind": "ConfigMap",
                  "metadata": {"name": "persisted-map-config", "namespace": ns},
                  "data": {"hazelcast": "map:\n  image-probe:\n    backup-count: 1\n    data-persistence:\n      enabled: true\n"}}
        kubectl("apply", "-f", "-", payload=json.dumps(config))
        agent = {"repository": "docker.io/hazelcast/platform-operator-agent", "version": "5.20.0"}
        if variant != "baseline":
            agent = {"repository": "docker.io/custom/platform-operator-agent", "version": "5.20.0-" + variant}
        hz = {"apiVersion": "hazelcast.com/v1alpha1", "kind": "Hazelcast",
              "metadata": {"name": "application-smoke", "namespace": ns},
              "spec": {"licenseKeySecretName": "test-license", "clusterSize": 1,
                       "repository": "docker.io/hazelcast/hazelcast-enterprise", "version": "5.7.1",
                       "agent": agent, "customConfigCmName": "persisted-map-config",
                       "resources": {"limits": {"memory": "1Gi", "cpu": "1000m"},
                                     "requests": {"memory": "512Mi", "cpu": "200m"}},
                       "persistence": {"pvc": {"accessModes": ["ReadWriteOnce"], "requestStorage": "1Gi"}},
                       "userCodeDeployment": {"remoteURLs": ["https://raw.githubusercontent.com/hazelcast/charts/master/README.md"]}}}
        kubectl("apply", "-f", "-", payload=json.dumps(hz))
    kubectl("scale", "deployment", "prototype-hazelcast-platform-operator",
            "-n", "operator-system", "--replicas=0")
    for variant in VARIANTS:
        wait_for("hazelcast", variant, "application-smoke",
                 lambda d: d.get("status", {}).get("phase") == "Running"
                 and d["status"].get("clusterSize") == 1)
        kubectl("patch", "hazelcast", "application-smoke", "-n", variant + "-smoke",
                "--type=merge", "-p", '{"spec":{"clusterSize":2}}')
    jar = ARTIFACTS / "hazelcast-enterprise-5.7.1.jar"
    kubectl("cp", "baseline-smoke/application-smoke-0:/opt/hazelcast/lib/hazelcast-enterprise-5.7.1.jar",
            str(jar), "-c", "hazelcast")
    subprocess.run(["javac", "--release", "17", "-cp", str(jar), "-d", str(ARTIFACTS),
                    "scripts/MapProbe.java"], check=True)


def probe(variant, action, value=""):
    forward = subprocess.Popen(
        KUBECTL + ["port-forward", "-n", variant + "-smoke",
                   "service/application-smoke", ":5701", "--address=127.0.0.1"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        line = forward.stdout.readline()
        match = re.search(r"127.0.0.1:(\d+)", line)
        if not match:
            raise AssertionError(f"Port forward failed: {line}")
        result = subprocess.run(
            ["java", "-cp", f"{ARTIFACTS}{os.pathsep}{ARTIFACTS}/hazelcast-enterprise-5.7.1.jar",
             "MapProbe", "127.0.0.1:" + match.group(1), action, value],
            capture_output=True, text=True, timeout=120,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        print(variant, result.stdout.strip(), flush=True)
    finally:
        forward.terminate()
        forward.wait(timeout=10)


def restore_clusters():
    for variant in VARIANTS:
        ns = variant + "-smoke"
        config = {
            "apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": "persisted-map-config", "namespace": ns},
            "data": {"hazelcast": "map:\n  image-probe:\n    backup-count: 1\n    data-persistence:\n      enabled: true\n"},
        }
        kubectl("apply", "-f", "-", payload=json.dumps(config))
        old = resource("hazelcast", variant)
        obj = {"apiVersion": old["apiVersion"], "kind": old["kind"],
               "metadata": {"name": "application-smoke", "namespace": ns}, "spec": old["spec"]}
        obj["spec"]["persistence"]["restore"] = {"hotBackupResourceName": "image-backup"}
        obj["spec"]["customConfigCmName"] = "persisted-map-config"
        (ARTIFACTS / f"{variant}-restore.json").write_text(json.dumps(obj, indent=2) + "\n")
        # Restore is immutable; follow the documented delete/recreate procedure.
        kubectl("delete", "hazelcast", "application-smoke", "-n", ns)
    for variant in VARIANTS:
        ns = variant + "-smoke"
        deadline = time.monotonic() + 120
        while json.loads(kubectl("get", "pods", "-n", ns, "-o", "json"))["items"]:
            assert time.monotonic() < deadline, "Old pods did not terminate"
            time.sleep(1)
        kubectl("apply", "-f", str(ARTIFACTS / f"{variant}-restore.json"))


def check_restored():
    results = []
    for variant in VARIANTS:
        obj = wait_for("hazelcast", variant, "application-smoke",
                       lambda d: d.get("status", {}).get("phase") == "Running"
                       and d["status"].get("clusterSize") == 2, timeout=300)
        probe(variant, "get", "before-backup")
        pods = json.loads(kubectl("get", "pods", "-n", variant + "-smoke", "-o", "json"))["items"]
        for pod in pods:
            assert all(c["state"].get("terminated", {}).get("exitCode") == 0
                       for c in pod["status"]["initContainerStatuses"])
        results.append({"variant": variant, "restore_status": obj["status"].get("restore"),
                        "restored_value": "before-backup", "init_containers_succeeded": True})
    (ARTIFACTS / "kubernetes-restore-verification.json").write_text(json.dumps(results, indent=2) + "\n")


def exercise_data():
    results = []
    for variant in VARIANTS:
        wait_for("hazelcast", variant, "application-smoke",
                 lambda d: d.get("status", {}).get("phase") == "Running"
                 and d["status"].get("clusterSize") == 2)
        probe(variant, "put", "before-backup")
        probe(variant, "jet")
        backup = {
            "apiVersion": "hazelcast.com/v1alpha1", "kind": "HotBackup",
            "metadata": {"name": "image-backup", "namespace": variant + "-smoke"},
            "spec": {"hazelcastResourceName": "application-smoke"},
        }
        kubectl("apply", "-f", "-", payload=json.dumps(backup))
    for variant in VARIANTS:
        backup = wait_for("hotbackup", variant, "image-backup",
                          lambda d: d.get("status", {}).get("state") == "Success")
        probe(variant, "put", "after-backup")
        results.append({"variant": variant, "map_rw": True, "jet_pipeline": True,
                        "scale_to_two": True, "backup_status": backup.get("status")})
    (ARTIFACTS / "kubernetes-data-verification.json").write_text(json.dumps(results, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=["all", "setup", "data", "restore", "check-restored"], default="all")
    parser.add_argument("--keep-cluster", action="store_true")
    args = parser.parse_args()
    if args.phase in ["all", "setup"]:
        setup()
    context = kubectl("config", "current-context").strip()
    assert context == "kind-custom-operator-images", "Use only the dedicated disposable kind cluster"
    try:
        if args.phase in ["all", "data"]:
            exercise_data()
        if args.phase in ["all", "restore"]:
            restore_clusters()
        if args.phase in ["all", "restore", "check-restored"]:
            check_restored()
        if args.phase == "all":
            summary = {
                "kubernetes_version": json.loads(kubectl("version", "-o", "json"))["serverVersion"]["gitVersion"],
                "operator_version": "5.20.0", "member_version": "5.7.1",
                "automated_scenario": "passed",
                "data_checks": json.loads((ARTIFACTS / "kubernetes-data-verification.json").read_text()),
                "restore_checks": json.loads((ARTIFACTS / "kubernetes-restore-verification.json").read_text()),
            }
            (ARTIFACTS / "kubernetes-verification.json").write_text(json.dumps(summary, indent=2) + "\n")
    finally:
        if args.phase == "all" and not args.keep_cluster:
            subprocess.run([KIND, "delete", "cluster", "--name", CLUSTER,
                            "--kubeconfig", KUBECONFIG], check=True)


if __name__ == "__main__":
    main()
