PYTHON ?= python3
NAME := healing-lab
CONFIG := $(CURDIR)/.kube/config
KUBE := kubectl --kubeconfig "$(CONFIG)" --context kind-$(NAME)
LAB := $(KUBE) -n $(NAME)
IMAGE := healing-lab:local

.PHONY: help test demo render up deploy monitor dashboard prometheus logs status errors slow unready restore dry-run auto verify down grafana crash pod-loss incidents
help:
	@echo 'Offline: make test | demo | render | incidents'
	@echo 'Local kind: make up | status | dashboard | logs | verify | down'
	@echo 'Inject a release: make errors | slow | unready | crash | pod-loss'
	@echo 'Controls: make dry-run | auto | restore'
	@echo 'Optional: make monitor then make grafana or make prometheus'

test:
	$(PYTHON) -m unittest discover -s tests -v

demo:
	$(PYTHON) -m healer.demo

render:
	kubectl kustomize deploy/base
	kubectl kustomize deploy/monitoring

up:
	@for tool in docker kind kubectl; do command -v "$$tool" >/dev/null || { echo "Missing $$tool (see README.md)"; exit 1; }; done
	@docker info >/dev/null || { echo "Start Docker Desktop and try again."; exit 1; }
	@mkdir -p .kube
	@if ! kind get clusters | grep -qx "$(NAME)"; then \
		kind create cluster --name $(NAME) --kubeconfig "$(CONFIG)" --wait 120s; \
	elif [ ! -s "$(CONFIG)" ]; then \
		echo 'A healing-lab cluster already exists outside this checkout. Refusing to take it over.'; exit 1; \
	fi
	$(MAKE) deploy

deploy:
	$(KUBE) get nodes
	docker build -t $(IMAGE) .
	kind load docker-image $(IMAGE) --name $(NAME)
	$(KUBE) apply -k deploy/base
	$(LAB) rollout restart deployment/inference deployment/healer
	$(LAB) rollout status deployment/inference --timeout=120s
	$(LAB) rollout status deployment/healer --timeout=120s

monitor:
	$(LAB) apply -k deploy/monitoring
	$(LAB) rollout status deployment/prometheus --timeout=120s
	$(LAB) rollout status deployment/grafana --timeout=180s
	$(LAB) rollout status deployment/pod-metrics --timeout=120s

grafana:
	$(LAB) port-forward service/grafana 3000:3000

pod-loss:
	$(PYTHON) -m scripts.pod_loss

dashboard:
	$(LAB) port-forward service/healer 9090:9090

prometheus:
	$(LAB) port-forward deployment/prometheus 9091:9090

logs:
	$(LAB) logs -f deployment/healer

status:
	$(LAB) get deployments,pods,services

errors slow unready crash:
	$(LAB) set env deployment/inference MODEL_RELEASE=v2-$@

restore:
	$(LAB) set env deployment/inference MODEL_RELEASE=v1

dry-run auto:
	$(LAB) set env deployment/healer APPLY_REPAIRS=$(if $(filter auto,$@),true,false)
	$(LAB) rollout status deployment/healer --timeout=120s

incidents:
	$(PYTHON) -m healer.incidents

verify:
	$(PYTHON) -m scripts.verify

down:
	$(KUBE) get nodes
	kind delete cluster --name $(NAME) --kubeconfig "$(CONFIG)"
