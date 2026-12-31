# Kubernetes Self-Healing Platform

A Python controller detects bad releases of a simulated inference API, restores a known-good configuration and verifies that service has recovered. The project runs in a dedicated **kind** cluster. An offline replay exercises the same policy without Docker, credentials or cloud resources.

## Try the offline demo

Use Python 3.10+ and Make. The application and tests use the Python standard library.

```sh
make test
make demo
open recovery-demo.html    # macOS, or open the file in your browser
```

Select an incident and click **Replay**. Drag the time slider to inspect the target release, HTTP responses, latency and controller decisions. The demo simulates time and Kubernetes state. Its recovery times are illustrative.

## Run on Kubernetes

Start Docker and install [kind](https://kind.sigs.k8s.io/docs/user/quick-start/) and [kubectl](https://kubernetes.io/docs/tasks/tools/). On macOS with Homebrew, use `brew install kind` if Docker Desktop already provides kubectl. The first run needs network access to pull the kind node and Python images.

```sh
make up
make status
make dashboard
```

Open [localhost:9090](http://localhost:9090) and leave the port-forward running. In a second terminal, run one fault command at a time. Wait for **Healthy** and a target of **v1** before injecting the next fault. The cooldown can delay the next repair by up to a minute.

| Command | Injected release | Evidence the controller looks for |
| --- | --- | --- |
| `make errors` | `v2-errors` | Pods are ready but a request to /predict returns HTTP 503 |
| `make slow` | `v2-slow` | Successful predictions take over 500 ms |
| `make unready` | `v2-unready` | New pods fail readiness and the rollout exceeds its progress deadline |

Try **unready** to see an important distinction. The previous pods continue serving HTTP 200 while the new release fails to progress. The controller checks the Deployment's observed generation and progress condition to detect that incident.

Run `make verify` from a healthy baseline to inject all three failures in sequence. It waits for the repair counter to increase by one, the release to return to v1, ready replicas to match the desired count and the controller to confirm recovery. This takes several minutes and includes cooldown time. The GitHub Actions workflow runs the tests, renders the manifests and exercises the kind cluster.

## How recovery works

```mermaid
flowchart TD
  D[Read Deployment] --> P[Probe inference Service]
  P --> S{Rollout state}
  S -->|In progress| W[Observe again]
  S -->|Complete| H{Response matches target release?}
  S -->|Deadline exceeded| F{Approved failure?}
  H -->|No| R[Flag for review]
  H -->|Yes| Q{Within limits?}
  Q -->|Yes| V[Verify two consecutive successes]
  Q -->|No| F
  F -->|No| R
  F -->|Yes| G{Three observations and guards pass?}
  G -->|No| W
  G -->|Yes| A[Patch release to v1]
  A --> W
```

- **Scope.** The controller targets only the inference Deployment in the healing-lab namespace. Its Role grants get and patch for that resource. Kubernetes RBAC limits the resource, while the code limits which fields it changes.
- **Policy.** The process defaults to dry run. The lab manifests enable repairs explicitly and opt in the target with an annotation. Paused, terminating and scaled-to-zero workloads are skipped. Only the three listed release and failure pairs qualify.
- **Concurrency.** The controller submits a JSON Patch that tests the resource version and current release before replacing MODEL_RELEASE and recording the repair timestamp. A conflict resets the observation streak. Kubernetes then rolls out the change.
- **Rate limit.** Each successful patch records a 60-second cooldown on the Deployment. This survives a controller restart. Counters and the most recent 120 observations are in memory.
- **Verification.** The controller waits for the rollout to finish and two good probes. A successful patch alone never marks the service healthy.

## Operate the lab

| Command | Purpose |
| --- | --- |
| `make logs` | Stream the controller's JSON decisions |
| `make dry-run` | Observe failures without patching the target |
| `make auto` | Re-enable repairs, including for an active eligible fault |
| `make restore` | Manually reset the target to v1 |
| `make monitor` then `make prometheus` | Deploy optional Prometheus and forward its UI to [localhost:9091](http://localhost:9091) |
| `make render` | Render both manifest sets with kubectl kustomize |
| `make deploy` | Rebuild and reload the local image after changing code |
| `make down` | Delete the dedicated healing-lab kind cluster and its ephemeral data |

The Makefile uses a private kubeconfig in `.kube/config` and an explicit `kind-healing-lab` context. To investigate a stuck rollout, run the following commands from the repository root.

```sh
kubectl --kubeconfig .kube/config --context kind-healing-lab -n healing-lab describe deployment inference
kubectl --kubeconfig .kube/config --context kind-healing-lab -n healing-lab get events --sort-by=.metadata.creationTimestamp
```

With the dashboard forwarded, inspect [status JSON](http://localhost:9090/api/status) or [Prometheus metrics](http://localhost:9090/metrics). Prometheus scrapes every five seconds and evaluates alerts for controller outages and sustained unhealthy state. No external notifications are configured.

Useful PromQL queries include `increase(healer_repairs_total[15m])` for recent repairs and `rate(healer_bad_probes_total[5m]) / rate(healer_probes_total[5m])` for the fraction of synthetic probes that failed or exceeded the latency limit.

## Scope and limitations

This is a single-controller learning lab with a deterministic HTTP workload. It restores one environment variable to a fixed baseline. It does not run an ML model, undo arbitrary image changes or repair a cluster-wide outage. Synthetic probes sample one response at a time and do not measure production traffic. Keep the unauthenticated dashboard and Prometheus local. Before adapting this to a shared cluster, review patch privileges, enforce field restrictions with admission policy, persist audit history and coordinate with any GitOps reconciler.
