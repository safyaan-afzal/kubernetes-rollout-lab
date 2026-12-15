# rollout-lab

[![CI](https://github.com/safyaan-afzal/kubernetes-rollout-lab/actions/workflows/ci.yaml/badge.svg)](https://github.com/safyaan-afzal/kubernetes-rollout-lab/actions/workflows/ci.yaml)

A small, self-contained project for practising the Kubernetes workflow I use day to day on AWS
(safe releases, alarms, rollback, observability), on a local [kind](https://kind.sigs.k8s.io/) cluster.

It deploys a tiny HTTP service and exercises: rolling updates with sampled availability checks, a deliberately bad
release that is contained and rolled back, probes, resource limits, autoscaling, graceful shutdown,
Prometheus/Grafana monitoring with an alert, and a CI pipeline that tests the application and the ingress/rollout/rollback path. HPA scaling and monitoring are separate manual demos.

```mermaid
flowchart LR
    U[Browser / curl] -->|rollout-lab.localtest.me:8080| I[Traefik]
    I --> S[Service]
    S --> P1[Pod]
    S --> P2[Pod]
    HPA[HPA<br/>2-5 replicas] -.scales.-> D[Deployment<br/>RollingUpdate]
    D --> P1
    D --> P2
    PR[Prometheus] -->|scrapes /metrics| S
    PR --> G[Grafana]
    PR --> A[Alert rules]
    GH[GitHub Actions] -->|build, test, kind e2e| D
```

## What's in the repo

| Path | Purpose |
| --- | --- |
| `app/` | Python service (standard library only) with `/healthz`, `/readyz`, `/metrics`, graceful SIGTERM handling, and unit tests |
| `Dockerfile` | Slim image, fixed non-root user |
| `k8s/` | Deployment, Service, Ingress, ConfigMap, HPA, PodDisruptionBudget, Kustomize |
| `monitoring/` | kube-prometheus-stack values, ServiceMonitor, alert rules |
| `.github/workflows/ci.yaml` | Unit tests, then a kind end-to-end run including a bad-release and rollback check |
| `Makefile` | One command per step (`make help`) |
| `docs/DESIGN.md` | Design decisions, trade-offs and what I would change for production |

## Prerequisites

Docker, [kind](https://kind.sigs.k8s.io/) v0.31.0 (or compatible), kubectl compatible with Kubernetes 1.35, Helm 3, Bash, curl, Python 3.12 and make. Allocate sufficient Docker CPU/RAM for three nodes (more if using monitoring). Host port 8080 must be free.

## Run it

```bash
make test            # unit tests
make up              # kind cluster, ingress, metrics-server, build, deploy
curl --resolve rollout-lab.localtest.me:8080:127.0.0.1 http://rollout-lab.localtest.me:8080/
```

### Automated rollout verification

On a fresh v1 cluster, run `make e2e` **instead of** steps 1–2 below. The script checks the v1 and v2 responses, samples HTTP traffic through the real ingress during both rollouts and rollback, requires `ProgressDeadlineExceeded`, and checks that healthy capacity remains available. It leaves the lab on v2. CI runs the same script. A passing run shows no failures in the sampled requests, not a universal zero-downtime guarantee.

### 1. Normal release (aiming for zero downtime)

```bash
make release VERSION=v2
make status
```

Because `maxUnavailable: 0` and `maxSurge: 1`, a new pod must pass its readiness probe before an old one is removed.

### 2. Bad release, contained then rolled back

```bash
make bad-release     # wait for ProgressDeadlineExceeded (roughly a minute or more)
make status          # old pods are still serving traffic
make rollback        # kubectl rollout undo
```

This is the same idea as alarm-gated canary deployments with automatic rollback on AWS CodeDeploy,
using Kubernetes primitives instead: readiness gates the rollout, and `progressDeadlineSeconds` marks it failed.

### 3. Autoscaling

```bash
make load            # in one terminal
kubectl --context kind-rollout-lab -n rollout-lab get hpa -w   # in another
```

Confirm metrics are available first with `kubectl --context kind-rollout-lab -n rollout-lab top pods`. Observe a scale-out if CPU crosses the target, then stop the load and allow the default scale-down stabilisation window (about 5 minutes).

### 4. Monitoring

```bash
make monitoring
kubectl --context kind-rollout-lab -n monitoring port-forward svc/monitoring-grafana 3000:80   # admin / admin
```

Open Grafana at http://localhost:3000. In another terminal run `kubectl --context kind-rollout-lab -n monitoring port-forward svc/monitoring-kube-prometheus-prometheus 9090:9090` and open http://localhost:9090/targets. Confirm `rollout-lab` is scraped, then build a dashboard from
`http_requests_total`, `app_info` and `kube_deployment_status_replicas_unavailable`.
To exercise the alerts, run `make bad-release` and leave the rollout stalled. In Prometheus, check the `RolloutLabStalledRollout` rule and wait for its one-minute pending period plus rule evaluation time. `RolloutLabPodsNotReady` detects unavailable replicas after two minutes. The HTTP error-rate rule only includes `/` traffic, not readiness probe failures. Then `make rollback` and confirm the alerts clear. Alertmanager is deliberately disabled.

### Clean up

```bash
make down
```

## Notes

- Secrets are created at deploy time by `make deploy` and are never stored in git (`k8s/secret.example.yaml` is a placeholder).
- App image tags are versioned (`v1`, `v2`); use a fresh tag for each release. The cluster image, metrics-server and Helm chart versions are pinned. The Python base image and GitHub action major tags still float.
- `make deploy` bootstraps v1 and reapplies the declared replica count; use `make release VERSION=v3` (a new tag) for later releases rather than reapplying the base.
- Make targets explicitly use `kind-$(CLUSTER)` so an unrelated current kubectl context is not targeted.
- The container image is loaded straight into kind, so there is no registry in this lab.

## What I learned

- **Readiness and liveness do different jobs.** Liveness decides whether the kubelet restarts a container; readiness decides whether the Service sends it traffic. In the bad-release test the new pods never became ready, so they never received traffic and were not restarted, and the old pods kept serving. With `maxUnavailable: 0`, that is what keeps a faulty release contained.
- **Kubernetes detects a failed rollout but does not roll it back.** After `progressDeadlineSeconds` the Deployment reports `ProgressDeadlineExceeded`, but the bad ReplicaSet stays in place until someone runs `kubectl rollout undo`. That differs from AWS CodeDeploy, where a CloudWatch alarm can trigger the rollback automatically. Getting that behaviour on Kubernetes needs extra tooling such as Argo Rollouts or Flagger.
- **Run the infrastructure in CI, not just the unit tests.** The unit tests passed, but my first Traefik install failed in CI because the chart expected the service type under `service.spec` rather than `service.type`. Only a real cluster in the pipeline caught it. The pipeline now runs the full release, bad release and rollback path and samples HTTP requests through the ingress. A passing run means no failures in the sampled requests, not a guarantee of zero downtime.

## What I would do next

- **Progressive delivery:** Argo Rollouts for canary releases with automatic, metric-driven rollback from Prometheus, closing the gap with CodeDeploy.
- **GitOps:** Argo CD to reconcile cluster state from Git and detect configuration drift, instead of CI pushing changes.
- **Production-shaped infrastructure:** run it on EKS provisioned with Terraform, with images in ECR and secrets from AWS Secrets Manager (via External Secrets Operator or the Secrets Store CSI driver) instead of Kubernetes Secrets created at deploy time.

Other deliberate gaps, such as TLS, NetworkPolicy and image scanning, are listed in `docs/DESIGN.md`.