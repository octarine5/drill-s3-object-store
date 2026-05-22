# Local kind deploy for s3-object-store.
# The app runs as a StatefulSet (per-replica persistent storage).
# Quick start: make all && make port-forward → curl http://localhost:8080

PROJECT     := s3-object-store
IMAGE       := s3-object-store:dev
CLUSTER     ?= sysdesign
NAMESPACE   ?= default
K8S         := k8s
KUBECTL     := kubectl -n $(NAMESPACE)

.PHONY: help cluster build load apply wait status logs port-forward clean teardown all

help: ## Show targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

cluster: ## Create local kind cluster (idempotent)
	@kind get clusters 2>/dev/null | grep -qx $(CLUSTER) || kind create cluster --name $(CLUSTER)

build: ## docker build the app image
	docker build -t $(IMAGE) .

load: build ## Load image into kind nodes
	kind load docker-image $(IMAGE) --name $(CLUSTER)

apply: ## Apply manifests
	kubectl apply -f $(K8S)/configmap.yaml
	kubectl apply -f $(K8S)/service.yaml
	kubectl apply -f $(K8S)/deployment.yaml

wait: ## Wait for the StatefulSet rollout
	$(KUBECTL) rollout status statefulset/$(PROJECT) --timeout=300s

status: ## Show all resources
	$(KUBECTL) get all,pvc

logs: ## Tail app logs (first replica)
	$(KUBECTL) logs statefulset/$(PROJECT) --tail=200 -f

port-forward: ## Forward Service to localhost:8080
	$(KUBECTL) port-forward svc/$(PROJECT) 8080:80

clean: ## Delete project resources
	kubectl delete -f $(K8S)/ --ignore-not-found

teardown: ## Destroy the kind cluster
	kind delete cluster --name $(CLUSTER)

all: cluster load apply wait ## End-to-end: cluster + image + apply + wait
