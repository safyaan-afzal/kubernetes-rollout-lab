# Design notes

## Choices and why

**Standard-library Python app.** No third-party Python dependencies means fewer packages to maintain; Python and the base image still need security updates. The app is
deliberately trivial; the point is how the platform treats it.

**Separate liveness and readiness probes.** Liveness (`/healthz`) answers "should the kubelet restart me?".
Readiness (`/readyz`) answers "should the Service send me traffic?". Mixing them up causes restart loops during
slow starts or dependency problems. A startup probe protects slow starts from the liveness probe.

**`maxUnavailable: 0`, `maxSurge: 1`.** The deployment controller aims to preserve desired available capacity during a release; this does not guarantee that every client request succeeds. If a new pod does not become ready,
the rollout stalls while the old pods keep serving. `progressDeadlineSeconds: 60` then marks the rollout as failed,
which is what `kubectl rollout status` and the CI job detect.

**Graceful shutdown.** On SIGTERM the app fails readiness, waits a few seconds so endpoint removal propagates, then
exits. `terminationGracePeriodSeconds` is longer than that delay. Without this, requests can hit a pod that is already stopping.

**Requests and limits.** CPU request only (no CPU limit) to avoid throttling, while the HPA scales on CPU utilisation
relative to the request. Memory has a limit so a leak is contained to one pod.

**PodDisruptionBudget and topology spread.** `minAvailable: 1` keeps a pod up during node drains. Soft topology spreading encourages placement across nodes, reducing (not eliminating) the chance of losing both replicas on one node.

**Locked-down container.** Non-root, read-only root filesystem, no privilege escalation, all capabilities dropped,
default seccomp profile.

**Secrets outside git.** The Makefile creates the secret at deploy time. The app reports only whether a token is
configured and never returns its value (there is a unit test for that).

**Bounded metric labels.** Unknown URL paths are counted under `path="other"` so a scanner cannot create unlimited
time series.

**CI runs the same story as the demo.** The pipeline deploys to kind with Traefik and metrics-server, verifies the version through ingress, performs a successful update, requires a failed progress condition for a bad release, and checks sampled HTTP availability and rollback recovery. HPA scale-out and Prometheus alert firing are manual exercises.

## Mapping to my AWS experience

| Here | At work (AWS) |
| --- | --- |
| Readiness-gated rolling update, `rollout undo` | CodeDeploy canary with CloudWatch alarm rollback |
| `PrometheusRule` alerts | CloudWatch alarms with runbooks |
| Graceful SIGTERM handling | Controlled Lambda deployments and safe redrive pacing |
| `kubectl rollout status` in CI | Pipeline stages that gate on deployment health |
| Kustomize base | Environment-specific parameters in SAM and Terraform |

## Production gaps (deliberately out of scope)

- **Secrets:** Kubernetes Secrets are only base64-encoded. Production would use an external secrets manager with KMS-backed encryption.
- **TLS and a registry:** no certificates (cert-manager) and no image registry; the image is loaded into kind.
- **NetworkPolicy:** NetworkPolicy enforcement depends on the CNI. It is not enabled or tested in this lab. Production would default-deny.
- **Progressive delivery:** a plain rolling update has no automatic metric-based rollback. Argo Rollouts or Flagger would add canary analysis.
- **GitOps:** CI deploys to an ephemeral test cluster, not production. Argo CD or Flux would reconcile from git.
- **Infrastructure as code for the cluster:** a managed cluster (EKS/AKS) would be created with Terraform.
- **Image scanning and signing:** add Trivy in CI and sign images.
- **Alertmanager** is disabled for the local footprint; alerts are visible in Prometheus only.

## Questions I should be ready to answer

1. How does the bad release aim to avoid downtime? (`maxUnavailable: 0` plus readiness.)
2. What is the difference between the liveness and readiness probes here, and what breaks if they are swapped?
3. Why is there a delay in the SIGTERM handler?
4. Why a memory limit but no CPU limit?
5. How would this differ on EKS or AKS?
6. How would you get automatic rollback on error rate rather than just readiness?
