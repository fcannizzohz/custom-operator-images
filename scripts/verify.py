#!/usr/bin/env python3
"""Compare application payloads and exercise upstream and custom runtimes."""

import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

VERSION = os.environ.get("VERSION", "5.20.0")
PREFIX = os.environ.get("OUTPUT_PREFIX", "custom")
VARIANTS = os.environ.get("VARIANTS", "ubi-9 scratch").split()
ARTIFACTS = Path(os.environ.get("ARTIFACTS_DIR", "artifacts"))
DOWNLOAD_URL = os.environ.get(
    "VERIFY_DOWNLOAD_URL",
    "https://raw.githubusercontent.com/hazelcast/charts/master/README.md",
)


def docker(*args, check=True):
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=90
    )
    if check and result.returncode:
        raise RuntimeError(f"docker {args}: exit {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree(path):
    return {
        str(p.relative_to(path)): digest(p)
        for p in sorted(path.rglob("*")) if p.is_file()
    }


def extract(ref, binary, dest):
    dest.mkdir(parents=True)
    cid = docker("create", ref).stdout.strip()
    try:
        for source, target in [
            (binary, "binary"), ("/licenses", "licenses"),
            ("/etc/pki/tls/certs/ca-bundle.crt", "ca.pem"),
            ("/etc/passwd", "passwd"), ("/etc/group", "group"),
            ("/etc/nsswitch.conf", "nsswitch.conf"), ("/tmp", "tmp"),
        ]:
            docker("cp", "-L", f"{cid}:{source}", str(dest / target))
    finally:
        docker("rm", "-f", cid)
    return json.loads(docker("image", "inspect", ref).stdout)[0]


def sidecar(ref, tls):
    cid = docker(
        "run", "-d", "--network", "bridge", "-p", "127.0.0.1::8443",
        "-v", f"{tls}:/tls:ro", ref, "sidecar",
        "-ca", "/tls/cert.pem", "-cert", "/tls/cert.pem", "-key", "/tls/key.pem",
    ).stdout.strip()
    try:
        state = json.loads(docker("inspect", cid).stdout)[0]
        port = state["NetworkSettings"]["Ports"]["8443/tcp"][0]["HostPort"]
        context = ssl.create_default_context(cafile=str(tls / "cert.pem"))
        context.load_cert_chain(tls / "cert.pem", tls / "key.pem")
        url = f"https://127.0.0.1:{port}/"
        for attempt in range(30):
            try:
                with urllib.request.urlopen(url, context=context, timeout=2) as r:
                    return [r.status, r.read().decode()]
            except urllib.error.HTTPError as error:
                return [error.code, error.read().decode()]
            except (OSError, urllib.error.URLError):
                if attempt == 29:
                    raise AssertionError(docker("logs", cid).stderr)
                time.sleep(0.1)
    finally:
        docker("rm", "-f", cid)


def agent_checks(ref, work, tls):
    work.mkdir()
    work.chmod(0o777)
    downloads = work / "downloads"
    downloads.mkdir(mode=0o777)
    downloads.chmod(0o777)
    docker("run", "--rm", "-v", f"{work}:/work", ref,
           "file-download-url", "-urls", DOWNLOAD_URL, "-dst", "/work/downloads")
    downloaded = tree(downloads)
    assert downloaded, "Agent downloaded no files"
    # Preserve the upstream's existing-file behavior, including a nonzero exit.
    repeated = docker("run", "--rm", "-v", f"{work}:/work", ref,
                      "file-download-url", "-urls", DOWNLOAD_URL,
                      "-dst", "/work/downloads", check=False)
    assert downloaded == tree(downloads)
    source = work / "source" / "hot-backup" / "backup-1"
    member = source / "00000000-0000-0000-0000-000000000001"
    member.mkdir(parents=True)
    (member / "probe.dat").write_bytes(b"snapshot payload\x00\x01")
    (work / "source").chmod(0o777)  # The agent writes its idempotency marker here.
    destination = work / "destination"
    destination.mkdir(mode=0o777)
    destination.chmod(0o777)
    (work / "restore.yaml").write_text(
        "initContainer:\n  restore:\n    pvc:\n"
        "      backupSequenceFolderName: backup-1\n"
        "      backupSourceBaseDir: /work/source\n"
        "      backupDestinationBaseDir: /work/destination\n"
        "      backupDir: /hot-backup\n      restoreID: probe\n"
    )
    restore_args = ["run", "--rm", "--network", "none", "--hostname", "hazelcast-0",
                    "-e", "CONFIG_FILE=/work/restore.yaml", "-v", f"{work}:/work",
                    ref, "execute-multiple-commands"]
    docker(*restore_args)
    assert tree(source) == tree(destination), "Restored files differ from the backup"
    docker(*restore_args)  # The restore lock must make repeated initialization safe.
    assert tree(source) == tree(destination)
    return {"https_download": downloaded, "repeat_download_exit": repeated.returncode,
            "local_restore": tree(destination), "sidecar_mtls": sidecar(ref, tls)}


def main():
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    results = []
    with tempfile.TemporaryDirectory(prefix="operator-verify-") as temp:
        root = Path(temp)
        tls = root / "tls"
        tls.mkdir(mode=0o755)
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-days", "1", "-subj", "/CN=localhost",
            "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-addext", "extendedKeyUsage=serverAuth,clientAuth",
            "-keyout", str(tls / "key.pem"), "-out", str(tls / "cert.pem"),
        ], check=True, capture_output=True)
        (tls / "key.pem").chmod(0o644)  # Ephemeral test key, readable by UID 65532.
        for name, binary in [
            ("platform-operator-agent", "/platform-operator-agent"),
            ("hazelcast-platform-operator", "/manager"),
        ]:
            upstream = f"hazelcast/{name}:{VERSION}"
            before_path = root / name / "upstream"
            before = extract(upstream, binary, before_path)
            help_before = docker("run", "--rm", "--network", "none", upstream, "--help")
            agent_before = None
            if name == "platform-operator-agent":
                agent_before = agent_checks(upstream, root / "agent-upstream", tls)
            for variant in VARIANTS:
                if variant == "alpine":
                    # Historical comparison variant has its own trust/user database.
                    continue
                ref = f"{PREFIX}/{name}:{VERSION}-{variant}"
                after_path = root / name / variant
                after = extract(ref, binary, after_path)
                for item in ["binary", "ca.pem", "passwd", "group", "nsswitch.conf"]:
                    assert digest(before_path / item) == digest(after_path / item), (ref, item)
                assert tree(before_path / "licenses") == tree(after_path / "licenses")
                assert (after_path / "tmp").stat().st_mode & 0o7777 == 0o1777
                for key in ["User", "Entrypoint", "WorkingDir", "ExposedPorts", "Volumes", "Healthcheck"]:
                    assert before["Config"].get(key) == after["Config"].get(key), (ref, key)
                assert (before["Config"].get("Cmd") or []) == (after["Config"].get("Cmd") or [])
                env = lambda cfg: dict(v.split("=", 1) for v in cfg["Config"]["Env"])
                assert env(before) == env(after), (ref, "environment")
                help_after = docker("run", "--rm", "--network", "none", ref, "--help")
                assert (help_before.stdout, help_before.stderr) == (help_after.stdout, help_after.stderr)
                if agent_before is not None:
                    for command in ["commands", "flags", "execute-multiple-commands", "file-download-url",
                                    "jar-download-bucket", "restore_pvc", "restore_pvc_local", "sidecar"]:
                        args = [command] if command == "commands" else [command, "-help"]
                        a = docker("run", "--rm", "--network", "none", upstream, *args, check=False)
                        b = docker("run", "--rm", "--network", "none", ref, *args, check=False)
                        assert (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr), (ref, command)
                    assert agent_before == agent_checks(ref, root / f"agent-{variant}", tls)
                result = {
                    "image": ref, "platform": f"{after['Os']}/{after['Architecture']}",
                    "binary_sha256": digest(after_path / "binary"),
                    "payload_config_and_help_match": True,
                    "agent_https_restore_and_sidecar_mtls_match": agent_before is not None,
                    "upstream_content_bytes": before["Size"], "custom_content_bytes": after["Size"],
                    "reduction_percent": round(100 * (1 - after["Size"] / before["Size"]), 1),
                }
                results.append(result)
                print(json.dumps(result), flush=True)
    (ARTIFACTS / "verification.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
