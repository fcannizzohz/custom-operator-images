# Custom operator images

> **Disclaimer:** This project is a proof of concept (POC) and is not fit for
> production use. It is provided for experimentation and evaluation only.

Repackage the published Hazelcast Platform Operator and agent binaries without
access to their private source repositories. The default build produces both
**UBI 9 Micro** and **scratch** variants of each component.

## Why this is useful

Customers may require every container to use their own hardened base image,
approved package set, vulnerability remediation process, or internal registry.
This approach lets them replace the operator and agent base images with a
company-approved image while retaining the published Hazelcast application
binaries. It requires neither private source access nor recompiling the
applications, and lets customers maintain their OS security baseline separately
from application upgrades.

For example, to try an internally hardened UBI 9 base:

```sh
UBI_BASE_IMAGE=registry.example.com/security/hardened-ubi9:approved \
  VARIANTS=ubi-9 sh scripts/build.sh
```

Each replacement still needs validation against the customer's security policy
and deployment configuration. This POC does not establish vendor certification
or support for an arbitrary custom image.

### More frequent OS updates for UBI operator and agent images

For both the Hazelcast Platform Operator and platform-operator-agent, customers
can maintain derived UBI images to apply available OS package fixes more often
than the vendor's application release cycle. If the source image includes
`microdnf`, a derived Dockerfile can switch to root, run
`microdnf upgrade -y && microdnf clean all`, and restore the original runtime
user. Regularly rebuilding and redeploying both images applies updates available
from their configured package repositories without waiting for a new operator
or agent release.

The **UBI 9 Micro variants in this repository do not include `microdnf`**.
To refresh their OS packages, update the pinned UBI Micro base digest (or supply
an updated, company-maintained base through `UBI_BASE_IMAGE`), rebuild both
images, verify them, and redeploy. Rebuilding with the same pinned base digest
alone does not fetch newer OS packages.

These updates cover OS packages, not the operator or agent binaries or their
embedded application dependencies. They also do not refresh the CA bundle copied
from the upstream application images. Customers own the rebuild, validation,
and deployment schedule; this approach does not imply a faster vendor update
cycle or broader support coverage.

## What this POC demonstrates

For operator and agent version `5.20.0` on `linux/arm64`, the tested application
workflows do not appear to depend on the original Linux distribution, its shared
libraries, shell, or package manager. The unchanged application binaries passed
the same checks on UBI 9 Micro and on scratch, which contains no distribution or
shared libraries. ELF inspection also found no dynamic interpreter or shared
library requirements in either binary.

This demonstrates that the application binaries can be separated from their
original OS userspace for these workflows. They still require a Linux kernel,
container/Kubernetes services, and runtime files such as CA certificates, user
lookup configuration, and writable directories. Those prerequisites are included
in the replacement images. The results support using a customer-hardened base;
they do not prove the absence of OS dependencies in every feature or future
release.

## Build and verify

Requirements: Docker Engine with BuildKit, registry access, Python 3, OpenSSL,
and a POSIX shell. Cross-architecture execution requires Docker emulation.

```sh
# Builds all four images for Apple Silicon and runs application checks.
sh scripts/build.sh

# Build for x86, or select one variant.
PLATFORM=linux/amd64 sh scripts/build.sh
VARIANTS=scratch sh scripts/build.sh

# Rerun verification without rebuilding.
python3 scripts/verify.py
```

Default output tags:

```text
custom/platform-operator-agent:5.20.0-ubi-9
custom/platform-operator-agent:5.20.0-scratch
custom/hazelcast-platform-operator:5.20.0-ubi-9
custom/hazelcast-platform-operator:5.20.0-scratch
```

Override `VERSION`, `PLATFORM`, `VARIANTS`, `OUTPUT_PREFIX`, `ARTIFACTS_DIR`, or
`UBI_BASE_IMAGE` through environment variables. Keep the operator, agent, and
Helm chart versions aligned. Before changing releases, review upstream metadata
and runtime dependencies. The previous Alpine prototype remains available as
`VARIANTS=alpine`; its historical payload layout is excluded from the strict
UBI/scratch comparisons.

The build script pulls upstream images, records their configuration/history,
and builds from resolved source digests. Evidence goes into ignored
`artifacts/`. No images are pushed or deployed by this script. Verification
uses Docker containers, temporary bind mounts, a public HTTPS download, and
short-lived local ports. `VERIFY_DOWNLOAD_URL` overrides the download fixture;
provide a URL with a stable filename and content.

## Image design

`images/<component>/Dockerfile` uses UBI 9 Micro. `Dockerfile.scratch` starts
from an empty filesystem. Both use published images as file donors, preserving:

- The byte-identical application binary (`/manager` or `/platform-operator-agent`).
- Application licenses and the original HTTPS CA trust bundle.
- Entrypoint, environment, working directory, UID/GID `65532:65532`, and agent port 8080.
- Original passwd/group/NSS configuration and writable `/tmp` with mode `1777`.

An isolated verification stage rejects ELF binaries with dynamic library or
interpreter requirements. Build tools do not enter the final images. These
binaries passed that check; a future dynamically linked release requires a new
runtime dependency assessment, particularly for scratch.

UBI 9 Micro is pinned to:

```text
registry.access.redhat.com/ubi9/ubi-micro@sha256:9a20f9b755ac6d976f5259bc482b244d61afc340fd3b435f4465d5b4c7ba6d50
```

Red Hat describes Micro as its smallest UBI variant. Of the ARM64 Micro images
pulled on 2026-12-10, UBI 9 had the smallest content size: 6.65 MB versus 10.34 MB
for UBI 8 and 7.13 MB for UBI 10. UBI 9 retains Red Hat/glibc userspace. Scratch
has no distribution, glibc, shell, or package manager. Both variants run on the
host's Linux kernel. Red Hat compatibility does not imply vendor certification
of these custom application images.

Preservation applies to **application features**, as requested. Original OS tools
such as microdnf, curl, and bash are not part of the scratch image. Use direct
binary commands for probes and Kubernetes container commands.

## Verification and limits

`scripts/verify.py` compares binary/license/CA hashes, user lookup files, runtime
configuration, and help output against the original images. It exercises the
agent's published command interfaces, a real HTTPS download (DNS plus trust
verification), repeated-download behavior, compound initialization, local backup
restoration and its idempotency lock, and sidecar TLS startup with a client
certificate. Restored fixture files must match their backup hashes. Checks run
as the configured nonroot user.

All four images were built and passed these checks on `linux/arm64`.

| Component | Original | UBI 9 Micro | Scratch |
| --- | ---: | ---: | ---: |
| Agent | 74.36 MB | 42.63 MB | 35.98 MB |
| Operator | 80.34 MB | 48.61 MB | 41.96 MB |

Sizes are Docker-reported **content sizes**, not unpacked disk usage. Detailed
results and SHA-256 hashes are in `artifacts/verification.json`.

The same binaries retain their application code paths. Cloud-specific backup,
credential mechanisms, WAN, and User Code Namespaces still require tests against
your actual providers and configuration. No regression was observed in the
tested application workflows; this is not a guarantee covering every possible
deployment or integration.

## End-to-end tests executed

The following scenarios passed against **all three image pairs**: the published
originals, custom UBI 9 Micro, and custom scratch. Tests used `linux/arm64`,
Kubernetes `1.34.0` in kind, operator/agent `5.20.0`, and Hazelcast Enterprise
`5.7.1` with a valid license.

| Scenario | What was verified | Result for all pairs |
| --- | --- | --- |
| Licensed startup and reconciliation | Operator readiness and a running Hazelcast cluster | Passed |
| User-code initialization | Agent init-container completed a real HTTPS download into the member's shared volume | Passed |
| Sidecar operation | Agent sidecar started and became ready alongside each member | Passed |
| Scaling | Operator expanded the cluster from one to two ready members | Passed |
| Persistent map operations | A client wrote data to a persistence-enabled map | Passed |
| Jet execution | A finite pipeline copied map entries into another map and the client checked its output | Passed |
| Local hot backup | Operator-managed `HotBackup` reached `Success` for both members | Passed |
| Automated snapshot restore | After changing the stored value, the cluster was deleted and recreated from its backup; init-containers succeeded and a client read the original saved value | Passed |

The restore check explicitly distinguished `before-backup` from `after-backup`,
so a normal restart retaining the later value would have failed. Results are
saved in `artifacts/kubernetes-data-verification.json`,
`artifacts/kubernetes-restore-verification.json`, and
`artifacts/kubernetes-verification.json`. Test clusters and their license secrets
were removed after collecting the results.

Separately, the Docker checks exercised TLS sidecar startup with a client
certificate, repeated downloads, local restore file hashes, and restore-lock
idempotency. External cloud storage, WAN, and User Code Namespaces were not
included in the end-to-end scenarios above.

## Optional Kubernetes integration test

With the four default images already built, install kind, Helm 3, kubectl 1.34,
and a JDK with `java` and `javac`. Then run:

```sh
LICENSE_FILE=/absolute/path/to/license python3 scripts/kubernetes-smoke.py
```

This helper uses the default operator version `5.20.0`, Hazelcast Enterprise
`5.7.1`, and a dedicated kind cluster named `custom-operator-images` on Kubernetes
`1.34.0`. It compares the original images with the UBI 9 and scratch pairs. It
checks licensed startup, HTTPS user-code initialization, scaling from one to two
members, persisted map reads/writes, a Jet pipeline, HotBackup, and snapshot
restoration. The restore assertion distinguishes the saved `before-backup` value
from the later `after-backup` value.

The helper refuses to create a cluster with that name if it already exists. It
uses a separate kubeconfig under `artifacts/` and passes the license through
stdin without saving it into reports. Successful complete runs remove the test
cluster; `--keep-cluster` retains it for inspection. Use `KIND_BIN` if kind is not
on `PATH`. Individual `--phase` options resume a prepared test environment.

An earlier exploratory test on Kubernetes 1.37 encountered a restore
reconciliation loop with upstream and both replacements. The corrected fixture
and matching Kubernetes 1.34 client/server passed without that loop. Kubernetes
1.37 compatibility is not established by this prototype.

## Using the images in Kubernetes

Push the required pair to a registry your cluster can pull from, or load them
into a disposable local cluster. Set Helm `image.repository` and `image.tag` for
the operator. Override the agent in the Hazelcast custom resource:

```yaml
spec:
  agent:
    repository: my-registry.example/prototype/platform-operator-agent
    version: 5.20.0-scratch
```

Use `5.20.0-ubi-9` for the Red Hat variant. Configure pull secrets if required.

## References

- [Red Hat UBI variants](https://developers.redhat.com/articles/ubi-faq)
- [Agent image tags](https://hub.docker.com/r/hazelcast/platform-operator-agent/tags)
- [Operator image tags](https://hub.docker.com/r/hazelcast/hazelcast-platform-operator/tags)
- [Custom image configuration](https://docs.hazelcast.com/operator/5.20/image-registry)
