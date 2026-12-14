SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
CLUSTER   ?= rollout-lab
VERSION   ?= v1
TOKEN     ?= local-dev-token
NODE_IMAGE ?= kindest/node:v1.35.0@sha256:452d707d4862f52530247495d180205e029056831160e22870e37e3f6c1ac31f
TRAEFIK_CHART ?= 43.0.1
MONITORING_CHART ?= 96.2.1
METRICS_SERVER ?= v0.8.1
NS := rollout-lab
IMAGE := rollout-lab
K := kubectl --context kind-$(CLUSTER)
H := helm --kube-context kind-$(CLUSTER)

.NOTPARALLEL:
.PHONY: help test cluster ingress metrics-server build deploy up release bad-release rollback status load monitoring monitoring-apply down e2e

help:            ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

test:            ## Run application tests
	cd app && python3 -m unittest -v

cluster:         ## Create a local kind cluster (1 control plane + 2 workers)
	kind create cluster --name $(CLUSTER) --image $(NODE_IMAGE) --config kind-config.yaml --wait 120s

ingress:         ## Install Traefik ingress controller
	$(H) repo add traefik https://traefik.github.io/charts --force-update
	$(H) upgrade --install traefik traefik/traefik --version $(TRAEFIK_CHART) \
	  -n traefik --create-namespace -f k8s/traefik-values.yaml --wait --timeout 5m

metrics-server:  ## Install metrics-server (kind needs insecure kubelet TLS)
	$(K) apply -f https://github.com/kubernetes-sigs/metrics-server/releases/download/$(METRICS_SERVER)/components.yaml
	$(K) patch -n kube-system deploy metrics-server --type=json \
	  -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
	$(K) -n kube-system rollout status deploy/metrics-server --timeout=180s
	$(K) wait --for=condition=Available apiservice/v1beta1.metrics.k8s.io --timeout=120s

build:           ## Build image: make build VERSION=v2
	docker build --build-arg APP_VERSION=$(VERSION) -t $(IMAGE):$(VERSION) .
	kind load docker-image $(IMAGE):$(VERSION) --name $(CLUSTER)

deploy:          ## Bootstrap v1 manifests and create the local demo secret
	$(K) apply -f k8s/namespace.yaml
	$(K) -n $(NS) create secret generic rollout-lab-secret --from-literal=API_TOKEN="$(TOKEN)" \
	  --dry-run=client -o yaml | $(K) apply -f -
	$(K) apply -k k8s/
	$(K) -n $(NS) rollout status deploy/rollout-lab --timeout=180s

up: cluster ingress metrics-server  ## Everything from scratch (v1)
	$(MAKE) build VERSION=v1
	$(MAKE) deploy

release:         ## Roll out a fresh version: make release VERSION=v2
	$(MAKE) build VERSION=$(VERSION)
	$(K) -n $(NS) set image deploy/rollout-lab app=$(IMAGE):$(VERSION)
	$(K) -n $(NS) rollout status deploy/rollout-lab --timeout=180s

bad-release:     ## Simulate bad readiness and require ProgressDeadlineExceeded
	$(K) -n $(NS) set env deploy/rollout-lab FAIL_READINESS=true
	@if $(K) -n $(NS) rollout status deploy/rollout-lab --timeout=150s; then \
	  echo 'Unexpected successful rollout'; exit 1; fi
	@test "$$($(K) -n $(NS) get deploy rollout-lab -o jsonpath='{.status.conditions[?(@.type=="Progressing")].reason}')" = ProgressDeadlineExceeded
	@echo "Rollout exceeded its progress deadline. Run 'make rollback' to recover."

rollback:        ## Undo the last rollout
	$(K) -n $(NS) rollout undo deploy/rollout-lab
	$(K) -n $(NS) rollout status deploy/rollout-lab --timeout=180s

status:          ## Show pods, rollout history and HPA
	$(K) -n $(NS) get pods -o wide
	$(K) -n $(NS) rollout history deploy/rollout-lab
	$(K) -n $(NS) get hpa

load:            ## Generate concurrent load (Ctrl-C to stop)
	$(K) -n $(NS) run load --rm -it --restart=Never --image=busybox:1.36 -- \
	  /bin/sh -c 'for i in 1 2 3 4 5 6 7 8; do (while true; do wget -q -O- http://rollout-lab/ >/dev/null; done) & done; wait'

monitoring:      ## Install Prometheus + Grafana with Helm
	$(H) repo add prometheus-community https://prometheus-community.github.io/helm-charts --force-update
	$(H) upgrade --install monitoring prometheus-community/kube-prometheus-stack \
	  --version $(MONITORING_CHART) -n monitoring --create-namespace -f monitoring/kube-prometheus-values.yaml --wait --timeout 10m
	$(MAKE) monitoring-apply

monitoring-apply: ## Apply the ServiceMonitor and alert rules
	$(K) apply -f monitoring/servicemonitor.yaml -f monitoring/alerts.yaml

e2e:             ## On a fresh v1 lab, test good release, bad release and rollback through ingress
	CLUSTER=$(CLUSTER) bash scripts/e2e.sh

down:            ## Delete the cluster
	kind delete cluster --name $(CLUSTER)
